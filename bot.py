import os
import re
import sys
import json
import wave
import base64
import datetime
import subprocess

import fitz  # PyMuPDF
from PIL import Image
from moviepy.editor import AudioFileClip, VideoClip
import numpy as np
from playwright.sync_api import sync_playwright

from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ---------- কনফিগারেশন ----------
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
OFFICIAL_URL = "https://www.kanchenjungalottery.com/today-result"
STATUS_FILE = os.path.join("dashboard", "status.json")

SLOT = os.environ.get("LOTTERY_SLOT", "11:55AM").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
GOOGLE_REFRESH_TOKEN = os.environ.get("GOOGLE_REFRESH_TOKEN", "").strip()
GOOGLE_DOC_ID = os.environ.get("GOOGLE_DOC_ID", "").strip()

NOW_IST = datetime.datetime.now(IST)
TODAY_STR = NOW_IST.strftime("%d-%m-%Y")
TODAY_SLASH = NOW_IST.strftime("%d/%m/%Y")
TODAY_READABLE = NOW_IST.strftime("%d %B %Y")


# ---------- ড্যাশবোর্ড স্ট্যাটাস ম্যানেজার ----------
status_data = {
    "date": TODAY_STR,
    "slot": SLOT,
    "updated_at": "",
    "overall_status": "RUNNING",
    "pdf_url": "",
    "youtube_url": "",
    "steps": [
        {"id": 1, "name": "অফিসিয়াল PDF ডাউনলোড", "state": "pending"},
        {"id": 2, "name": "Google Docs আপডেট", "state": "pending"},
        {"id": 3, "name": "AI বাংলা ভয়েস তৈরি", "state": "pending"},
        {"id": 4, "name": "16:9 ফুল-স্ক্রিন স্ক্রল ও হাইলাইট ভিডিও", "state": "pending"},
        {"id": 5, "name": "YouTube অ্যাডভান্সড SEO আপলোড", "state": "pending"},
    ],
    "logs": [],
}


def now_ist_str():
    return datetime.datetime.now(IST).strftime("%I:%M:%S %p IST")


def save_status():
    os.makedirs("dashboard", exist_ok=True)
    status_data["updated_at"] = now_ist_str()
    with open(STATUS_FILE, "w", encoding="utf-8") as f:
        json.dump(status_data, f, ensure_ascii=False, indent=2)


def log(msg):
    ts = datetime.datetime.now(IST).strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    status_data["logs"].append(line)
    save_status()


def set_step(step_id, state):
    for s in status_data["steps"]:
        if s["id"] == step_id:
            s["state"] = state
            break
    save_status()


# ---------- ধাপ ১: Playwright দিয়ে অটো-ক্লিক করে PDF ডাউনলোড ----------
def download_bhutan_pdf(slot):
    set_step(1, "running")
    log(f"অটো-ব্রাউজার চালু করে পেজ খোলা হচ্ছে: {OFFICIAL_URL} (স্লট: {slot})")

    slot_upper = slot.upper().replace(" ", "")
    if "11:55" in slot_upper or "11.55" in slot_upper:
        keywords = ["11.55", "11:55", "MORNING"]
        fallback_idx = 0
    elif "4PM" in slot_upper or "4:00" in slot_upper:
        keywords = ["4.00", "4:00", "DAY"]
        fallback_idx = 1
    else:
        keywords = ["6.00", "6:00", "8.00", "8:00", "EVENING"]
        fallback_idx = 2

    pdf_path = "result.pdf"

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()

        page.goto(OFFICIAL_URL, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2000)

        buttons = page.locator("a:has-text('PDF FILE'), button:has-text('PDF FILE')")
        total_btns = buttons.count()
        log(f"পেজে মোট {total_btns}টি 'PDF FILE' বাটন পাওয়া গেছে।")

        if total_btns == 0:
            browser.close()
            raise RuntimeError("ওয়েবসাইটে কোনো 'PDF FILE' বাটন পাওয়া যায়নি।")

        target_btn = None
        for i in range(total_btns):
            btn = buttons.nth(i)
            parent_text = btn.locator("xpath=..").inner_text().upper()
            grandparent_text = btn.locator("xpath=../..").inner_text().upper()
            combined = parent_text + " " + grandparent_text
            if any(k in combined for k in keywords):
                target_btn = btn
                log(f"{slot} স্লটের সঠিক বাটন চিহ্নিত হয়েছে (বাটন #{i + 1})।")
                break

        if target_btn is None:
            idx = min(fallback_idx, total_btns - 1)
            target_btn = buttons.nth(idx)
            log(f"ফলব্যাক বাটন #{idx + 1} নির্বাচন করা হয়েছে।")

        try:
            with page.expect_download(timeout=30000) as download_info:
                target_btn.click()
            download = download_info.value
            download.save_as(pdf_path)
            status_data["pdf_url"] = download.url or OFFICIAL_URL
            log(f"ফাইল ডাউনলোড সম্পন্ন: {download.suggested_filename}")
        except Exception as e:
            browser.close()
            raise RuntimeError(f"বাটনে ক্লিক করার পর PDF ডাউনলোড হয়নি (রেজাল্ট এখনো আপলোড নাও হয়ে থাকতে পারে): {e}")

        browser.close()

    if not os.path.exists(pdf_path):
        raise RuntimeError("PDF ফাইল সেভ করা যায়নি।")

    with open(pdf_path, "rb") as f:
        header = f.read(4)
    if header != b"%PDF":
        raise RuntimeError("ডাউনলোড হওয়া ফাইলটি বৈধ PDF নয়।")

    log("অফিসিয়াল PDF সফলভাবে ডাউনলোড ও ভ্যালিডেট হয়েছে।")
    set_step(1, "done")
    return pdf_path


# ---------- PDF টেক্সট এক্সট্রাক্ট ও অ্যাডভান্সড SEO ডেসক্রিপশন তৈরি ----------
def extract_pdf_text(pdf_path):
    doc = fitz.open(pdf_path)
    text = "\n".join(page.get_text("text") for page in doc)
    doc.close()
    return text.strip()


def build_advanced_description(ai_data):
    prize_highlights = ai_data.get(
        "prize_highlights",
        "🏆 ১ম পুরস্কার ও অন্যান্য বিজয়ী নম্বর ভিডিওতে ফুল-স্ক্রিন হাইলাইট করে দেখানো হয়েছে।"
    )
    intro_text = ai_data.get(
        "intro_text",
        f"আজকের ({TODAY_STR}) ভুটান কাঞ্চনজঙ্ঘা লটারি {SLOT} ড্র-এর অফিশিয়াল রেজাল্ট প্রকাশিত হয়েছে। এই ভিডিওতে প্রতিটি বিজয়ী নম্বর ফুল-স্ক্রিন ও লাল বক্সে হাইলাইট করে স্পষ্টভাবে দেখানো হয়েছে।"
    )
    extra_keywords = ai_data.get("extra_keywords", [])
    extra_kw_lines = "\n".join(f"🔹 {kw}" for kw in extra_keywords[:12]) if extra_keywords else ""

    desc = f"""╔══════════════════════════════════════════╗
   🏆 ভুটান লটারি রেজাল্ট | {TODAY_STR} | {SLOT} 🏆
╚══════════════════════════════════════════╝

✨ {intro_text}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📌 আজকের ড্র-এর গুরুত্বপূর্ণ তথ্য (Draw Details)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📅 তারিখ (Date) : {TODAY_STR} ({TODAY_READABLE})
⏰ সময় (Draw Slot) : {SLOT} (IST)
🎟️ লটারি (Lottery) : Bhutan / Kanchenjunga State Lottery
📺 রেজাল্ট মোড : 16:9 Full-Screen Auto-Scroll & Live Highlight

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🏅 প্রধান পুরস্কারের হাইলাইটস (Prize Highlights)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
{prize_highlights}

*(সম্পূর্ণ ও নিখুঁত নম্বর মেলানোর জন্য ভিডিওটি শুরু থেকে শেষ পর্যন্ত মনোযোগ দিয়ে দেখুন।)*

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🔔 প্রতিদিন সবার আগে রেজাল্ট পেতে যা করবেন:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
✅ ভিডিওটি ভালো লাগলে একটি 👍 LIKE দিন।
✅ প্রতিদিন ১১:৫৫ AM, ৪:০০ PM এবং ৮:০০ PM-এর লাইভ রেজাল্ট সবার আগে পেতে চ্যানেলটি SUBSCRIBE করে 🔔 বেল আইকনটি All করে রাখুন।
✅ আপনার কোনো নম্বর মিলে গেলে নিচে কমেন্ট করে জানাতে ভুলবেন না!

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🔎 দর্শকদের সর্বাধিক সার্চ করা কিওয়ার্ড (Your Queries):
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🔹 Bhutan Lottery Result Today {TODAY_STR}
🔹 Bhutan Lottery Result {SLOT} Live
🔹 Kanchenjunga Lottery Result Today {TODAY_SLASH}
🔹 Bhutan State Lottery Result Today PDF
🔹 ভুটান লটারি রেজাল্ট আজকের {SLOT}
🔹 কাঞ্চনজঙ্ঘা লটারি রেজাল্ট {TODAY_STR}
🔹 আজকের ভুটান লটারি সংবাদ লাইভ
🔹 Bhutan Lottery Sambad Today Result
🔹 Kanchenjunga Morning Day Evening Result
🔹 Today Lottery Result Live West Bengal
🔹 Bhutan Lottery 1st Prize Number Today
{extra_kw_lines}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
⚠️ ডিসক্লেমার (Disclaimer):
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
এই ভিডিওটি শুধুমাত্র তথ্য ও সংবাদ পরিবেশনের উদ্দেশ্যে তৈরি। আমরা কোনো ধরনের লটারি বিক্রি বা জুয়া উৎসাহিত করি না। যেকোনো পুরস্কার দাবি করার আগে অবশ্যই অফিশিয়াল গেজেট বা অনুমোদিত ওয়েবসাইটের সাথে আপনার টিকিট নম্বর মিলিয়ে নেবেন।

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#️⃣ ট্রেন্ডিং হ্যাশট্যাগ (Hashtags):
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#BhutanLotteryResult #KanchenjungaLottery #BhutanLotteryToday #LotteryResultToday #BhutanLottery{SLOT.replace(':', '').replace(' ', '')} #ভুটান_লটারি_রেজাল্ট #কাঞ্চনজঙ্ঘা_লটারি #আজকের_লটারি_রেজাল্ট #LotterySambad #TodayLotteryResult #BhutanStateLottery #LotteryLive #MorningLotteryResult #DayLotteryResult #EveningLotteryResult #LotteryNewsBangla #OfficialLotteryResult
"""
    # YouTube ডেসক্রিপশন লিমিট সর্বোচ্চ ৫০০০ অক্ষর
    return desc.strip()[:4950]


def sanitize_youtube_tags(tag_list):
    # YouTube ট্যাগস মোট ৫০০ অক্ষরের মধ্যে রাখতে হবে
    base_tags = [
        f"Bhutan Lottery Result {TODAY_STR}",
        f"Bhutan Lottery {SLOT}",
        "Bhutan Lottery Result Today",
        "Kanchenjunga Lottery Result Today",
        f"Kanchenjunga Lottery {TODAY_STR}",
        "ভুটান লটারি রেজাল্ট আজকের",
        "কাঞ্চনজঙ্ঘা লটারি রেজাল্ট",
        "Bhutan State Lottery Live",
        "Today Lottery Result Live",
        "Lottery Sambad Today",
        f"Bhutan Lottery {TODAY_SLASH}",
        "ভুটান লটারি সংবাদ",
        "Lottery Result Bangla",
        "West Bengal Lottery Result",
        "Bhutan Morning Lottery",
        "Bhutan Day Lottery",
        "Bhutan Evening Lottery",
    ]
    combined = []
    seen = set()
    for t in (tag_list or []) + base_tags:
        clean_t = str(t).strip().replace("<", "").replace(">", "")
        if clean_t and clean_t.lower() not in seen:
            seen.add(clean_t.lower())
            combined.append(clean_t)

    final_tags = []
    total_chars = 0
    for t in combined:
        # প্রতিটি ট্যাগের সাথে কমা/কোটেশন মিলিয়ে নিরাপদ হিসাব
        cost = len(t) + 3
        if total_chars + cost <= 480:
            final_tags.append(t)
            total_chars += cost
        else:
            break
    return final_tags


def generate_bangla_script_and_seo(client, pdf_text):
    prompt = f"""
তুমি একজন পেশাদার বাংলা সংবাদ পাঠক ও YouTube SEO এক্সপার্ট। নিচে আজকের ({TODAY_STR}) ভুটান (কাঞ্চনজঙ্ঘা) লটারির {SLOT} ড্র-এর PDF থেকে পাওয়া টেক্সট দেওয়া হলো:

{pdf_text[:3800]}

নিচের JSON ফরম্যাটে উত্তর দাও (অন্য কোনো লেখা দিও না):
{{
  "voice_script": "বাংলায় ৪৫-৬০ সেকেন্ডের স্পষ্ট ও আকর্ষণীয় রেজাল্ট ঘোষণার স্ক্রিপ্ট। শুরুতে তারিখ ও স্লট বলে ১ম পুরস্কার, ২য় পুরস্কার, ৩য় পুরস্কার ও অন্যান্য পুরস্কারের গুরুত্বপূর্ণ নম্বরগুলো ধীরে ধীরে পড়ে শোনাবে এবং শেষে দর্শকদের স্ক্রিনে হাইলাইট হওয়া সব নম্বর মিলিয়ে নিতে ও চ্যানেল সাবস্ক্রাইব করতে বলবে।",
  "intro_text": "YouTube ডেসক্রিপশনের শুরুতে দেওয়ার জন্য ২-৩ লাইনের আকর্ষণীয় ও SEO-সমৃদ্ধ বাংলা ভূমিকা।",
  "prize_highlights": "ডেসক্রিপশনে দেখানোর জন্য সুন্দর সিম্বল (🥇, 🥈, 🥉, 🎫) সহ ১ম, ২য়, ৩য় ও কনসোলেশন পুরস্কারের নম্বরগুলোর পরিষ্কার তালিকা (প্রতিটি আলাদা লাইনে)।",
  "doc_summary": "Google Docs-এ সেভ করার জন্য তারিখ, স্লট ও প্রধান পুরস্কারের নম্বরগুলোর পরিষ্কার বাংলা তালিকা।",
  "yt_title": "YouTube-এর জন্য হাই-CTR ও SEO ফ্রেন্ডলি বাংলা+ইংরেজি টাইটেল (৯৫ অক্ষরের মধ্যে, যেমন: 🔴 Bhutan Lottery Result Today {TODAY_STR} {SLOT} | ভুটান লটারি রেজাল্ট লাইভ)",
  "extra_keywords": ["আরও ৮-১০টি হাই-সার্চ বাংলা ও ইংরেজি লটারি কিওয়ার্ড"],
  "yt_tags": ["১০-১৫টি সেরা SEO ট্যাগ (বাংলা ও ইংরেজি মিশিয়ে)"]
}}
"""
    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    ai_data = json.loads(response.text)
    ai_data["yt_description"] = build_advanced_description(ai_data)
    ai_data["yt_tags"] = sanitize_youtube_tags(ai_data.get("yt_tags", []))
    return ai_data


# ---------- Google OAuth ক্রেডেনশিয়াল ----------
def get_google_creds():
    return Credentials(
        token=None,
        refresh_token=GOOGLE_REFRESH_TOKEN,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
    )


# ---------- ধাপ ২: Google Docs আপডেট ----------
def update_google_doc(creds, doc_summary):
    set_step(2, "running")
    if not GOOGLE_DOC_ID:
        log("GOOGLE_DOC_ID সেট করা নেই, ধাপটি এড়িয়ে যাওয়া হলো।")
        set_step(2, "done")
        return

    try:
        docs_service = build("docs", "v1", credentials=creds)
        entry = f"\n\n==============================\nতারিখ: {TODAY_STR} | স্লট: {SLOT}\n==============================\n{doc_summary}\n"
        docs_service.documents().batchUpdate(
            documentId=GOOGLE_DOC_ID,
            body={"requests": [{"insertText": {"location": {"index": 1}, "text": entry}}]},
        ).execute()
        log("Google Docs সফলভাবে আপডেট করা হয়েছে।")
    except Exception as e:
        log(f"সতর্কতা: Google Docs আপডেট করা যায়নি, পরবর্তী ধাপে যাওয়া হচ্ছে: {e}")

    set_step(2, "done")


# ---------- ধাপ ৩: বাংলা ভয়েস তৈরি (Gemini v1beta + অটো ব্যাকআপ) ----------
def generate_voiceover(script_text):
    set_step(3, "running")
    log("Gemini Algenib ভয়েস (v1beta) ব্যবহার করে বাংলা অডিও তৈরি হচ্ছে...")

    try:
        tts_client = genai.Client(
            api_key=GEMINI_API_KEY,
            http_options={"api_version": "v1beta"},
        )
        response = tts_client.models.generate_content(
            model="gemini-2.5-flash-preview-tts",
            contents=script_text,
            config=types.GenerateContentConfig(
                response_modalities=["AUDIO"],
                speech_config=types.SpeechConfig(
                    voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Algenib")
                    )
                ),
            ),
        )

        audio_bytes = None
        for part in response.candidates[0].content.parts:
            if getattr(part, "inline_data", None) and part.inline_data.data:
                raw = part.inline_data.data
                audio_bytes = raw if isinstance(raw, bytes) else base64.b64decode(raw)
                break

        if audio_bytes:
            wav_path = "voiceover.wav"
            if audio_bytes[:4] == b"RIFF":
                with open(wav_path, "wb") as f:
                    f.write(audio_bytes)
            else:
                with wave.open(wav_path, "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(24000)
                    wf.writeframes(audio_bytes)

            log("Gemini Algenib বাংলা ভয়েসওভার সফলভাবে তৈরি হয়েছে।")
            set_step(3, "done")
            return wav_path
    except Exception as e:
        log(f"Gemini TTS এ সমস্যা হয়েছে ({e}), অটো-ব্যাকআপ বাংলা ভয়েস চালু করা হচ্ছে...")

    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "edge-tts"])
    mp3_path = "voiceover.mp3"
    subprocess.check_call([
        "edge-tts",
        "--voice", "bn-IN-BashkarNeural",
        "--text", script_text,
        "--write-media", mp3_path,
    ])
    log("ব্যাকআপ বাংলা ভয়েসওভার সফলভাবে তৈরি হয়েছে।")
    set_step(3, "done")
    return mp3_path


# ---------- ধাপ ৪: 16:9 ফুল-স্ক্রিন স্মুথ স্ক্রল ও প্রতিটি নাম্বার হাইলাইট ভিডিও ----------
def create_zoom_video(pdf_path, audio_path):
    set_step(4, "running")
    log("PDF-এর সব পেজ 16:9 ফুল-স্ক্রিন সাইজে (1920px চওড়া) সাজিয়ে নাম্বার হাইলাইট ভিডিও তৈরি হচ্ছে...")

    W, H = 1920, 1080
    doc = fitz.open(pdf_path)

    page_images = []
    num_boxes = []
    y_offset = 0

    for page_idx, page in enumerate(doc):
        scale = W / page.rect.width
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        if img.width != W:
            img = img.resize((W, int(img.height * (W / img.width))), Image.Resampling.LANCZOS)

        page_images.append(img)

        words = page.get_text("words")
        for w in words:
            x0, y0, x1, y1, text = w[0], w[1], w[2], w[3], w[4]
            if re.search(r"\d{4,}", text):
                bx0 = max(0, int(x0 * scale))
                by0 = max(0, int(y0 * scale) + y_offset)
                bx1 = min(W, int(x1 * scale))
                by1 = int(y1 * scale) + y_offset
                if bx1 > bx0 and by1 > by0:
                    num_boxes.append((bx0, by0, bx1, by1))

        y_offset += img.height

    doc.close()

    total_h = max(H, sum(im.height for im in page_images))
    canvas = Image.new("RGB", (W, total_h), (255, 255, 255))
    curr_y = 0
    for im in page_images:
        canvas.paste(im, (0, curr_y))
        curr_y += im.height

    base_np = np.array(canvas, dtype=np.uint8)
    max_scroll = max(0, total_h - H)

    num_boxes.sort(key=lambda b: (b[1] // 28, b[0]))
    log(f"মোট পেজ: {len(page_images)}টি | মোট উচ্চতা: {total_h}px | হাইলাইটের জন্য {len(num_boxes)}টি নাম্বার পাওয়া গেছে।")

    audio_clip = AudioFileClip(audio_path)
    duration = max(15.0, audio_clip.duration + 1.5)
    fps = 24
    total_frames = int(duration * fps) + 2

    raw_scrolls = np.zeros(total_frames, dtype=np.float64)
    lead_in = 1.2
    lead_out = 1.2
    active_dur = max(1.0, duration - lead_in - lead_out)

    for fi in range(total_frames):
        t = fi / fps
        p = min(max((t - lead_in) / active_dur, 0.0), 1.0)
        if num_boxes:
            idx = min(int(p * len(num_boxes)), len(num_boxes) - 1)
            by_center = (num_boxes[idx][1] + num_boxes[idx][3]) / 2.0
            target_y = min(max(by_center - H * 0.48, 0.0), float(max_scroll))
            raw_scrolls[fi] = target_y
        else:
            raw_scrolls[fi] = p * max_scroll

    win = max(1, int(fps * 0.9))
    kernel = np.ones(win) / win
    padded = np.pad(raw_scrolls, (win // 2, win - 1 - win // 2), mode="edge")
    smooth_scrolls = np.convolve(padded, kernel, mode="valid")

    row_tint = np.array([255, 245, 157], dtype=np.float32)
    box_tint = np.array([255, 235, 59], dtype=np.float32)
    border_color = np.array([229, 57, 53], dtype=np.uint8)

    def make_frame(t):
        fi = min(int(t * fps), total_frames - 1)
        scroll_y = int(round(smooth_scrolls[fi]))
        scroll_y = min(max(scroll_y, 0), max_scroll)

        frame = base_np[scroll_y:scroll_y + H, 0:W].copy()
        p = min(max((t - lead_in) / active_dur, 0.0), 1.0)

        if num_boxes:
            idx = min(int(p * len(num_boxes)), len(num_boxes) - 1)
            bx0, by0, bx1, by1 = num_boxes[idx]

            sx0 = max(0, bx0 - 10)
            sx1 = min(W, bx1 + 10)
            sy0 = max(0, (by0 - scroll_y) - 6)
            sy1 = min(H, (by1 - scroll_y) + 6)

            if sy1 > sy0 and sx1 > sx0:
                ry0 = max(0, sy0 - 4)
                ry1 = min(H, sy1 + 4)
                frame[ry0:ry1, :] = (
                    frame[ry0:ry1, :].astype(np.float32) * 0.86 + row_tint * 0.14
                ).astype(np.uint8)

                frame[sy0:sy1, sx0:sx1] = (
                    frame[sy0:sy1, sx0:sx1].astype(np.float32) * 0.58 + box_tint * 0.42
                ).astype(np.uint8)

                bw = 4
                frame[sy0:min(sy0 + bw, sy1), sx0:sx1] = border_color
                frame[max(sy1 - bw, sy0):sy1, sx0:sx1] = border_color
                frame[sy0:sy1, sx0:min(sx0 + bw, sx1)] = border_color
                frame[sy0:sy1, max(sx1 - bw, sx0):sx1] = border_color
        else:
            bar_y = int((H * 0.15) + p * (H * 0.70))
            ry0 = max(0, bar_y - 26)
            ry1 = min(H, bar_y + 26)
            frame[ry0:ry1, :] = (
                frame[ry0:ry1, :].astype(np.float32) * 0.75 + box_tint * 0.25
            ).astype(np.uint8)

        return frame

    video = VideoClip(make_frame, duration=duration).set_audio(audio_clip)
    out_path = "bhutan_lottery_video.mp4"
    video.write_videofile(
        out_path,
        fps=fps,
        codec="libx264",
        audio_codec="aac",
        preset="ultrafast",
        logger=None,
    )
    video.close()
    audio_clip.close()

    log("16:9 ফুল-স্ক্রিন স্মুথ স্ক্রল ও হাইলাইট ভিডিও সফলভাবে তৈরি হয়েছে।")
    set_step(4, "done")
    return out_path


# ---------- ধাপ ৫: YouTube অ্যাডভান্সড SEO আপলোড ----------
def upload_to_youtube(creds, video_path, seo):
    set_step(5, "running")
    log("YouTube চ্যানেলে অ্যাডভান্সড SEO টাইটেল, ডেসক্রিপশন ও ট্যাগসহ ভিডিও আপলোড শুরু হয়েছে...")

    youtube = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": seo.get("yt_title", f"Bhutan Lottery Result Today {TODAY_STR} {SLOT}")[:100],
            "description": seo.get("yt_description", f"Bhutan Lottery Result {TODAY_STR} {SLOT}"),
            "tags": seo.get("yt_tags", ["Bhutan Lottery", "Today Result"]),
            "categoryId": "25",
            "defaultLanguage": "bn",
            "defaultAudioLanguage": "bn",
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(video_path, chunksize=-1, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = request.execute()

    video_id = response.get("id")
    yt_url = f"https://www.youtube.com/watch?v={video_id}"
    status_data["youtube_url"] = yt_url

    log(f"YouTube-এ ভিডিও সফলভাবে আপলোড হয়েছে! লিংক: {yt_url}")
    set_step(5, "done")
    return yt_url


# ---------- মেইন ফাংশন ----------
def main():
    save_status()
    try:
        if not GEMINI_API_KEY:
            raise RuntimeError("GEMINI_API_KEY সেট করা নেই।")

        client = genai.Client(api_key=GEMINI_API_KEY)
        creds = get_google_creds()

        pdf_path = download_bhutan_pdf(SLOT)
        pdf_text = extract_pdf_text(pdf_path)
        seo = generate_bangla_script_and_seo(client, pdf_text)

        update_google_doc(creds, seo["doc_summary"])
        audio_path = generate_voiceover(seo["voice_script"])
        video_path = create_zoom_video(pdf_path, audio_path)
        upload_to_youtube(creds, video_path, seo)

        status_data["overall_status"] = "SUCCESS"
        log("সবগুলো ধাপ সফলভাবে সম্পন্ন হয়েছে!")
        save_status()

    except Exception as e:
        status_data["overall_status"] = "ERROR"
        for s in status_data["steps"]:
            if s["state"] == "running":
                s["state"] = "error"
        log(f"ত্রুটি: {e}")
        save_status()
        raise


if __name__ == "__main__":
    main()
