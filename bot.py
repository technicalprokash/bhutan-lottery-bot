import os
import re
import sys
import json
import time
import asyncio
import datetime
import subprocess

import pymupdf  # PyMuPDF
from PIL import Image
from moviepy.audio.AudioClip import AudioArrayClip
from moviepy.editor import AudioFileClip, VideoClip, concatenate_audioclips
import numpy as np
from playwright.sync_api import sync_playwright

try:
    import edge_tts
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "edge-tts"])
    import edge_tts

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
        {"id": 2, "name": "Google Docs আপডেট ও রিড", "state": "pending"},
        {"id": 3, "name": "বাংলা + ইংলিশ-নম্বর সিঙ্কড ভয়েস", "state": "pending"},
        {"id": 4, "name": "16:9 ফুল-স্ক্রিন সিঙ্কড হাইলাইট ভিডিও", "state": "pending"},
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
            raise RuntimeError(f"বাটনে ক্লিক করার পর PDF ডাউনলোড হয়নি: {e}")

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


# ---------- PDF টেক্সট এক্সট্রাক্ট ও অ্যাডভান্সড SEO তৈরি ----------
def extract_pdf_text(pdf_path):
    doc = pymupdf.open(pdf_path)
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
        f"আজকের ({TODAY_STR}) ভুটান কাঞ্চনজঙ্ঘা লটারি {SLOT} ড্র-এর অফিশিয়াল রেজাল্ট প্রকাশিত হয়েছে। Google Docs-এ আপডেট করা সম্পূর্ণ তালিকা অনুযায়ী নম্বরগুলো হাইলাইট করে দেখানো হয়েছে।"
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
📺 রেজাল্ট মোড : 16:9 Full-Screen Doc-Synced Highlight

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🏅 প্রধান পুরস্কারের হাইলাইটস (Prize Highlights)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
{prize_highlights}

*(Google Docs-এ আপডেট হওয়া সম্পূর্ণ নম্বরগুলো ক্রমানুসারে পড়ে ও হাইলাইট করে দেখানো হয়েছে।)*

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
    return desc.strip()[:4950]


def sanitize_youtube_tags(tag_list):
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
        cost = len(t) + 3
        if total_chars + cost <= 480:
            final_tags.append(t)
            total_chars += cost
        else:
            break
    return final_tags


def generate_seo_and_doc_summary(client, pdf_text):
    prompt = f"""
তুমি একজন YouTube SEO এক্সপার্ট। নিচে আজকের ({TODAY_STR}) ভুটান (কাঞ্চনজঙ্ঘা) লটারির {SLOT} ড্র-এর PDF থেকে পাওয়া টেক্সট দেওয়া হলো:

{pdf_text[:4500]}

নিচের JSON ফরম্যাটে উত্তর দাও (অন্য কোনো লেখা দিও না):
{{
  "intro_text": "YouTube ডেসক্রিপশনের শুরুতে দেওয়ার জন্য ২-৩ লাইনের আকর্ষণীয় ও SEO-সমৃদ্ধ বাংলা ভূমিকা।",
  "prize_highlights": "ডেসক্রিপশনে দেখানোর জন্য সুন্দর সিম্বল (🥇, 🥈, 🥉, 🎫) সহ ১ম, ২য়, ৩য় ও কনসোলেশন পুরস্কারের নম্বরগুলোর পরিষ্কার তালিকা (প্রতিটি আলাদা লাইনে)।",
  "doc_summary": "Google Docs-এ সেভ করার জন্য তারিখ ({TODAY_STR}), স্লট ({SLOT}) ও সম্পূর্ণ পুরস্কারের নম্বরগুলোর পরিষ্কার তালিকা (প্রতিটি লাইনে ১টি করে অংশ বা নম্বর)।",
  "yt_title": "YouTube-এর জন্য হাই-CTR ও SEO ফ্রেন্ডলি বাংলা+ইংরেজি টাইটেল (৯৫ অক্ষরের মধ্যে)",
  "extra_keywords": ["আরও ৮-১০টি হাই-সার্চ বাংলা ও ইংরেজি লটারি কিওয়ার্ড"],
  "yt_tags": ["১০-১৫টি সেরা SEO ট্যাগ (বাংলা ও ইংরেজি মিশিয়ে)"]
}}
"""
    models_to_try = [
        "gemini-3.5-flash-lite",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
    ]
    last_error = None

    for model_name in models_to_try:
        for attempt in range(1, 3):
            try:
                log(f"SEO ও ডক সামারি তৈরি হচ্ছে ({model_name}, চেষ্টা #{attempt})...")
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(response_mime_type="application/json"),
                )
                ai_data = json.loads(response.text)
                ai_data["yt_description"] = build_advanced_description(ai_data)
                ai_data["yt_tags"] = sanitize_youtube_tags(ai_data.get("yt_tags", []))
                return ai_data
            except Exception as e:
                last_error = e
                log(f"{model_name} (চেষ্টা #{attempt}) ব্যর্থ হয়েছে: {e}")
                time.sleep(3)

    raise RuntimeError(f"সবগুলো AI মডেলেই চেষ্টা ব্যর্থ হয়েছে: {last_error}")


# ---------- Google OAuth ক্রেডেনশিয়াল ----------
def get_google_creds():
    return Credentials(
        token=None,
        refresh_token=GOOGLE_REFRESH_TOKEN,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
    )


# ---------- ধাপ ২: Google Docs আপডেট ও সম্পূর্ণ টেক্সট পড়া ----------
def _extract_doc_plain_text(doc_obj):
    parts = []
    for element in doc_obj.get("body", {}).get("content", []):
        paragraph = element.get("paragraph")
        if not paragraph:
            continue
        line_chunks = []
        for elem in paragraph.get("elements", []):
            txt = elem.get("textRun", {}).get("content", "")
            if txt:
                line_chunks.append(txt)
        line = "".join(line_chunks).strip()
        if line:
            parts.append(line)
    return "\n".join(parts)


def sync_and_read_google_doc(creds, doc_summary, fallback_pdf_text):
    set_step(2, "running")
    if not GOOGLE_DOC_ID:
        log("GOOGLE_DOC_ID সেট করা নেই, PDF/সামারি থেকেই সম্পূর্ণ পাঠ্য নেওয়া হচ্ছে।")
        set_step(2, "done")
        return (doc_summary or fallback_pdf_text).strip()

    docs_service = None
    try:
        docs_service = build("docs", "v1", credentials=creds)
        entry = (
            f"\n\n==============================\n"
            f"তারিখ: {TODAY_STR} | স্লট: {SLOT}\n"
            f"==============================\n{doc_summary}\n"
        )
        docs_service.documents().batchUpdate(
            documentId=GOOGLE_DOC_ID,
            body={"requests": [{"insertText": {"location": {"index": 1}, "text": entry}}]},
        ).execute()
        log("Google Docs সফলভাবে আপডেট করা হয়েছে।")
    except Exception as e:
        log(f"সতর্কতা: Google Docs আপডেট করা যায়নি ({e})। বিদ্যমান ডক পড়ার চেষ্টা করা হচ্ছে...")

    try:
        if docs_service is None:
            docs_service = build("docs", "v1", credentials=creds)
        doc_obj = docs_service.documents().get(documentId=GOOGLE_DOC_ID).execute()
        doc_text = _extract_doc_plain_text(doc_obj)
        if doc_text.strip():
            log(f"Google Docs থেকে সম্পূর্ণ লেখা পড়া হয়েছে ({len(doc_text)} অক্ষর)।")
            set_step(2, "done")
            return doc_text.strip()
    except Exception as e:
        log(f"সতর্কতা: Google Docs থেকে লেখা পড়া যায়নি ({e})।")

    set_step(2, "done")
    return (doc_summary or fallback_pdf_text).strip()


# ---------- ডক ফাইল থেকে বাংলা কথা ও ইংলিশ নম্বর আলাদা করে সেগমেন্ট তৈরি ----------
def _split_line_into_speech_parts(line):
    token_pattern = re.compile(r"[A-Za-z0-9]{3,}")
    parts = []
    pos = 0
    for m in token_pattern.finditer(line):
        bn_part = re.sub(r"[^\u0980-\u09FF\s।,!?০-৯]", " ", line[pos:m.start()])
        bn_part = re.sub(r"\s+", " ", bn_part).strip()
        if len(re.findall(r"[\u0980-\u09FF]", bn_part)) >= 2:
            parts.append(("bn", bn_part))

        tok = m.group(0)
        spoken_en = " ".join(list(tok)) if re.fullmatch(r"\d{4,}", tok) else tok
        parts.append(("en", spoken_en, tok))
        pos = m.end()

    tail_bn = re.sub(r"[^\u0980-\u09FF\s।,!?০-৯]", " ", line[pos:])
    tail_bn = re.sub(r"\s+", " ", tail_bn).strip()
    if len(re.findall(r"[\u0980-\u09FF]", tail_bn)) >= 2:
        parts.append(("bn", tail_bn))
    return parts


def build_segments_from_doc_text(doc_text):
    raw_lines = [ln.strip() for ln in re.split(r"[\r\n]+", doc_text) if ln.strip()]
    segments = []

    for line in raw_lines:
        if set(line) <= set("=-═━*#_"):
            continue
        speech_parts = _split_line_into_speech_parts(line)
        if not speech_parts:
            continue

        last_tok = ""
        for item in speech_parts:
            if item[0] == "en":
                last_tok = item[2]
                segments.append({
                    "lang": "en",
                    "text": item[1],
                    "target_number": item[2],
                })
            else:
                segments.append({
                    "lang": "bn",
                    "text": item[1],
                    "target_number": last_tok,
                })

    if not segments:
        segments.append({
            "lang": "bn",
            "text": f"আজ {TODAY_STR} তারিখের ভুটান লটারি {SLOT} রেজাল্ট দেখানো হচ্ছে।",
            "target_number": "",
        })
    return segments


# ---------- ধাপ ৩: বাংলা কথা + ইংলিশ নম্বর সিঙ্কড ভয়েস তৈরি ----------
async def _synth_part_async(text, out_path, lang="bn", rate="-4%"):
    cleaned = re.sub(r"[\r\n\t]+", " ", str(text)).strip()
    if not cleaned:
        return False

    voices = (
        ["en-IN-PrabhatNeural", "en-US-GuyNeural"]
        if lang == "en"
        else ["bn-IN-BashkarNeural", "bn-BD-PradeepNeural"]
    )
    for v in voices:
        try:
            communicate = edge_tts.Communicate(text=cleaned, voice=v, rate=rate)
            await communicate.save(out_path)
            if os.path.exists(out_path) and os.path.getsize(out_path) > 200:
                return True
        except Exception:
            continue
    return False


def generate_synced_voiceover_from_doc(doc_text):
    set_step(3, "running")
    segments = build_segments_from_doc_text(doc_text)
    log(f"ডক ফাইলের লেখা থেকে {len(segments)}টি ভয়েস সেগমেন্ট তৈরি হচ্ছে...")

    timeline = []
    audio_clips = []
    current_time = 0.0

    for idx, seg in enumerate(segments):
        text = str(seg.get("text", "")).strip()
        lang = seg.get("lang", "bn")
        target_num = str(seg.get("target_number", "")).strip()
        if not text:
            continue

        seg_path = f"seg_{idx}.mp3"
        ok = asyncio.run(_synth_part_async(text, seg_path, lang=lang, rate="-4%"))

        if ok:
            clip = AudioFileClip(seg_path)
        else:
            log(f"সতর্কতা: সেগমেন্ট #{idx} ({lang}) এ অডিও আসেনি, ছোট বিরতি দিয়ে এগোনো হচ্ছে।")
            silence_dur = 0.6 if lang == "en" else 0.4
            samples = np.zeros((int(24000 * silence_dur), 2), dtype=np.float32)
            clip = AudioArrayClip(samples, fps=24000)

        dur = max(0.2, clip.duration)
        audio_clips.append(clip)
        timeline.append({
            "start": current_time,
            "end": current_time + dur,
            "target_number": target_num,
            "lang": lang,
            "text": text,
        })
        current_time += dur

    if not audio_clips:
        raise RuntimeError("ডক ফাইল থেকে কোনো অডিও সেগমেন্ট তৈরি করা যায়নি।")

    final_audio_path = "voiceover_from_doc.mp3"
    combined_audio = concatenate_audioclips(audio_clips)
    combined_audio.write_audiofile(final_audio_path, fps=24000, logger=None)

    for c in audio_clips:
        c.close()
    combined_audio.close()

    log(f"সিঙ্কড ভয়েস তৈরি সম্পন্ন (মোট সময়: {current_time:.1f} সেকেন্ড)।")
    set_step(3, "done")
    return final_audio_path, timeline


# ---------- পিডিএফ-এ নির্দিষ্ট নাম্বারের অবস্থান (Box) খোঁজা ----------
def find_matching_box(target_number, pdf_words, used_indices):
    if not target_number:
        return None

    clean_target = re.sub(r"[^A-Za-z0-9]", "", target_number).upper()
    digits_only = re.sub(r"\D", "", target_number)

    if not clean_target and not digits_only:
        return None

    for i, w in enumerate(pdf_words):
        if i in used_indices:
            continue
        w_clean = re.sub(r"[^A-Za-z0-9]", "", w["text"]).upper()
        if clean_target and w_clean == clean_target:
            used_indices.add(i)
            return w["box"]

    if len(digits_only) >= 4:
        for i, w in enumerate(pdf_words):
            if i in used_indices:
                continue
            w_digits = re.sub(r"\D", "", w["text"])
            if w_digits == digits_only:
                used_indices.add(i)
                return w["box"]

        for i, w in enumerate(pdf_words):
            if i in used_indices:
                continue
            w_digits = re.sub(r"\D", "", w["text"])
            if len(w_digits) >= 4 and (digits_only.endswith(w_digits) or w_digits.endswith(digits_only)):
                used_indices.add(i)
                return w["box"]

    return None


# ---------- ধাপ ৪: 16:9 ফুল-স্ক্রিন সিঙ্কড স্ক্রল ও হাইলাইট ভিডিও ----------
def create_synced_video(pdf_path, audio_path, timeline):
    set_step(4, "running")
    log("ভয়েসের সাথে সিঙ্ক করে 16:9 ফুল-স্ক্রিন হাইলাইট ভিডিও তৈরি হচ্ছে...")

    W, H = 1920, 1080
    doc = pymupdf.open(pdf_path)

    page_images = []
    pdf_words = []
    y_offset = 0

    for page in doc:
        scale = W / page.rect.width
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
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
                    pdf_words.append({"text": text, "box": (bx0, by0, bx1, by1)})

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

    used_indices = set()
    matched_count = 0
    for item in timeline:
        box = find_matching_box(item["target_number"], pdf_words, used_indices)
        item["box"] = box
        if box:
            matched_count += 1

    log(f"মোট পেজ: {len(page_images)}টি | ডকের সাথে {matched_count}টি নম্বর সিঙ্ক হয়েছে।")

    audio_clip = AudioFileClip(audio_path)
    duration = audio_clip.duration + 0.5
    fps = 24
    total_frames = int(duration * fps) + 2

    raw_scrolls = np.zeros(total_frames, dtype=np.float64)
    frame_boxes = [None] * total_frames
    last_scroll = 0.0

    for fi in range(total_frames):
        t = fi / fps
        active_item = None
        active_idx = -1
        for idx, item in enumerate(timeline):
            if item["start"] <= t < item["end"]:
                active_item = item
                active_idx = idx
                break

        if active_item is not None:
            box = active_item["box"]
            frame_boxes[fi] = box if active_item.get("lang") == "en" else None
            if box is not None:
                by_center = (box[1] + box[3]) / 2.0
                target_y = min(max(by_center - H * 0.46, 0.0), float(max_scroll))
                raw_scrolls[fi] = target_y
                last_scroll = target_y
            else:
                if active_idx == 0:
                    raw_scrolls[fi] = 0.0
                    last_scroll = 0.0
                elif active_idx == len(timeline) - 1:
                    seg_p = (t - active_item["start"]) / max(0.1, active_item["end"] - active_item["start"])
                    raw_scrolls[fi] = last_scroll + seg_p * (max_scroll - last_scroll)
                else:
                    raw_scrolls[fi] = last_scroll
        else:
            raw_scrolls[fi] = last_scroll

    win = max(1, int(fps * 0.7))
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
        box = frame_boxes[fi]

        if box is not None:
            bx0, by0, bx1, by1 = box
            sx0 = max(0, bx0 - 12)
            sx1 = min(W, bx1 + 12)
            sy0 = max(0, (by0 - scroll_y) - 8)
            sy1 = min(H, (by1 - scroll_y) + 8)

            if sy1 > sy0 and sx1 > sx0:
                ry0 = max(0, sy0 - 4)
                ry1 = min(H, sy1 + 4)
                frame[ry0:ry1, :] = (
                    frame[ry0:ry1, :].astype(np.float32) * 0.86 + row_tint * 0.14
                ).astype(np.uint8)

                frame[sy0:sy1, sx0:sx1] = (
                    frame[sy0:sy1, sx0:sx1].astype(np.float32) * 0.55 + box_tint * 0.45
                ).astype(np.uint8)

                bw = 5
                frame[sy0:min(sy0 + bw, sy1), sx0:sx1] = border_color
                frame[max(sy1 - bw, sy0):sy1, sx0:sx1] = border_color
                frame[sy0:sy1, sx0:min(sx0 + bw, sx1)] = border_color
                frame[sy0:sy1, max(sx1 - bw, sx0):sx1] = border_color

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

    log("16:9 ফুল-স্ক্রিন ডক-সিঙ্কড হাইলাইট ভিডিও সফলভাবে তৈরি হয়েছে।")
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
        seo = generate_seo_and_doc_summary(client, pdf_text)

        doc_text = sync_and_read_google_doc(creds, seo["doc_summary"], pdf_text)
        audio_path, timeline = generate_synced_voiceover_from_doc(doc_text)
        video_path = create_synced_video(pdf_path, audio_path, timeline)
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
