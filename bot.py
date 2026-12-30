import os
import re
import sys
import json
import time
import asyncio
import datetime
import subprocess

import pymupdf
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
        if total_btns == 0:
            browser.close()
            raise RuntimeError("ওয়েবসাইটে কোনো 'PDF FILE' বাটন পাওয়া যায়নি।")

        target_btn = None
        for i in range(total_btns):
            btn = buttons.nth(i)
            combined = (btn.locator("xpath=..").inner_text() + " " + btn.locator("xpath=../..").inner_text()).upper()
            if any(k in combined for k in keywords):
                target_btn = btn
                break
        if target_btn is None:
            target_btn = buttons.nth(min(fallback_idx, total_btns - 1))

        with page.expect_download(timeout=30000) as download_info:
            target_btn.click()
        download = download_info.value
        download.save_as(pdf_path)
        status_data["pdf_url"] = download.url or OFFICIAL_URL
        browser.close()

    with open(pdf_path, "rb") as f:
        if f.read(4) != b"%PDF":
            raise RuntimeError("ডাউনলোড হওয়া ফাইলটি বৈধ PDF নয়।")

    log("অফিসিয়াল PDF সফলভাবে ডাউনলোড হয়েছে।")
    set_step(1, "done")
    return pdf_path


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
        f"আজকের ({TODAY_STR}) ভুটান কাঞ্চনজঙ্ঘা লটারি {SLOT} ড্র-এর অফিশিয়াল রেজাল্ট প্রকাশিত হয়েছে।"
    )
    extra_keywords = ai_data.get("extra_keywords", [])
    extra_kw_lines = "\n".join(f"🔹 {kw}" for kw in extra_keywords[:12])

    desc = f"""╔══════════════════════════════════════════╗
   🏆 ভুটান লটারি রেজাল্ট | {TODAY_STR} | {SLOT} 🏆
╚══════════════════════════════════════════╝

✨ {intro_text}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📌 আজকের ড্র-এর গুরুত্বপূর্ণ তথ্য
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
📅 তারিখ : {TODAY_STR} ({TODAY_READABLE})
⏰ সময় : {SLOT} (IST)
🎟️ লটারি : Bhutan / Kanchenjunga State Lottery

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🏅 প্রধান পুরস্কারের হাইলাইটস
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
{prize_highlights}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🔎 দর্শকদের সর্বাধিক সার্চ করা কিওয়ার্ড
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🔹 Bhutan Lottery Result Today {TODAY_STR}
🔹 Bhutan Lottery Result {SLOT} Live
🔹 Kanchenjunga Lottery Result Today {TODAY_SLASH}
🔹 ভুটান লটারি রেজাল্ট আজকের {SLOT}
🔹 কাঞ্চনজঙ্ঘা লটারি রেজাল্ট {TODAY_STR}
{extra_kw_lines}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
⚠️ ডিসক্লেমার
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
এই ভিডিওটি শুধুমাত্র তথ্য পরিবেশনের উদ্দেশ্যে তৈরি। পুরস্কার দাবি করার আগে অফিশিয়াল গেজেট বা ওয়েবসাইটের সাথে নম্বর মিলিয়ে নেবেন।

#BhutanLotteryResult #KanchenjungaLottery #BhutanLotteryToday #ভুটান_লটারি_রেজাল্ট #কাঞ্চনজঙ্ঘা_লটারি #LotterySambad
"""
    return desc.strip()[:4950]


def sanitize_youtube_tags(tag_list):
    base_tags = [
        f"Bhutan Lottery Result {TODAY_STR}",
        f"Bhutan Lottery {SLOT}",
        "Bhutan Lottery Result Today",
        "Kanchenjunga Lottery Result Today",
        "ভুটান লটারি রেজাল্ট আজকের",
        "কাঞ্চনজঙ্ঘা লটারি রেজাল্ট",
        "Lottery Sambad Today",
    ]
    final_tags, seen, total = [], set(), 0
    for t in (tag_list or []) + base_tags:
        clean = str(t).strip().replace("<", "").replace(">", "")
        if clean and clean.lower() not in seen and total + len(clean) + 3 <= 480:
            seen.add(clean.lower())
            final_tags.append(clean)
            total += len(clean) + 3
    return final_tags


def generate_seo_and_doc_summary(client, pdf_text):
    prompt = f"""
তুমি একজন YouTube SEO এক্সপার্ট। নিচে আজকের ({TODAY_STR}) ভুটান লটারির {SLOT} ড্র-এর PDF টেক্সট দেওয়া হলো:
{pdf_text[:4500]}

JSON ফরম্যাটে উত্তর দাও:
{{
  "intro_text": "২-৩ লাইনের বাংলা ভূমিকা।",
  "prize_highlights": "১ম, ২য়, ৩য় পুরস্কারের তালিকা।",
  "doc_summary": "তারিখ ({TODAY_STR}), স্লট ({SLOT}) ও সম্পূর্ণ নম্বরগুলোর তালিকা (প্রতি লাইনে ১টি অংশ বা নম্বর)।",
  "yt_title": "SEO টাইটেল (৯৫ অক্ষরের মধ্যে)",
  "extra_keywords": ["৮টি কিওয়ার্ড"],
  "yt_tags": ["১২টি ট্যাগ"]
}}
"""
    for model_name in ["gemini-3.5-flash-lite", "gemini-2.5-flash", "gemini-flash-latest"]:
        for attempt in range(1, 3):
            try:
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
                log(f"{model_name} চেষ্টা #{attempt} ব্যর্থ: {e}")
                time.sleep(3)

    log("সব AI মডেল ব্যর্থ হয়েছে; PDF টেক্সট থেকেই ফলব্যাক SEO ও doc_summary তৈরি করা হচ্ছে।")
    clean_lines = [ln.strip() for ln in pdf_text.splitlines() if ln.strip()][:80]
    fallback_data = {
        "intro_text": f"আজকের ({TODAY_STR}) ভুটান লটারি {SLOT} ড্র-এর অফিশিয়াল রেজাল্ট প্রকাশিত হয়েছে।",
        "prize_highlights": "\n".join(f"🎫 {ln}" for ln in clean_lines[:10]) or "🎫 বিস্তারিত নম্বর ভিডিওতে দেখুন।",
        "doc_summary": f"তারিখ: {TODAY_STR}\nস্লট: {SLOT}\n" + "\n".join(clean_lines),
        "yt_title": f"Bhutan Lottery Result Today {TODAY_STR} {SLOT} | ভুটান লটারি রেজাল্ট"[:95],
        "extra_keywords": [],
        "yt_tags": [],
    }
    fallback_data["yt_description"] = build_advanced_description(fallback_data)
    fallback_data["yt_tags"] = sanitize_youtube_tags([])
    return fallback_data


def get_google_creds():
    return Credentials(
        token=None,
        refresh_token=GOOGLE_REFRESH_TOKEN,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
    )


def _extract_doc_plain_text(doc_obj):
    parts = []
    for element in doc_obj.get("body", {}).get("content", []):
        paragraph = element.get("paragraph")
        if not paragraph:
            continue
        line = "".join(e.get("textRun", {}).get("content", "") for e in paragraph.get("elements", [])).strip()
        if line:
            parts.append(line)
    return "\n".join(parts)


def sync_and_read_google_doc(creds, doc_summary, fallback_pdf_text):
    set_step(2, "running")
    if not GOOGLE_DOC_ID:
        set_step(2, "done")
        return (doc_summary or fallback_pdf_text).strip()

    docs_service = None
    try:
        docs_service = build("docs", "v1", credentials=creds)
        entry = f"\n\n==============================\nতারিখ: {TODAY_STR} | স্লট: {SLOT}\n==============================\n{doc_summary}\n"
        docs_service.documents().batchUpdate(
            documentId=GOOGLE_DOC_ID,
            body={"requests": [{"insertText": {"location": {"index": 1}, "text": entry}}]},
        ).execute()
        log("Google Docs আপডেট হয়েছে।")
    except Exception as e:
        log(f"Google Docs আপডেট স্কিপ করা হয়েছে ({e})।")

    try:
        if docs_service is None:
            docs_service = build("docs", "v1", credentials=creds)
        doc_text = _extract_doc_plain_text(docs_service.documents().get(documentId=GOOGLE_DOC_ID).execute())
        if doc_text.strip():
            log(f"Google Docs থেকে {len(doc_text)} অক্ষর পড়া হয়েছে।")
            set_step(2, "done")
            return doc_text.strip()
    except Exception as e:
        log(f"Google Docs রিড স্কিপ করা হয়েছে ({e})।")

    set_step(2, "done")
    return (doc_summary or fallback_pdf_text).strip()


def _split_line_into_speech_parts(line):
    token_pattern = re.compile(r"[A-Za-z0-9]{3,}")
    parts, pos = [], 0
    for m in token_pattern.finditer(line):
        bn_part = re.sub(r"\s+", " ", re.sub(r"[^\u0980-\u09FF\s।,!?০-৯]", " ", line[pos:m.start()])).strip()
        if len(re.findall(r"[\u0980-\u09FF]", bn_part)) >= 2:
            parts.append(("bn", bn_part))
        tok = m.group(0)
        spoken_en = " ".join(list(tok)) if re.fullmatch(r"\d{4,}", tok) else tok
        parts.append(("en", spoken_en, tok))
        pos = m.end()
    tail_bn = re.sub(r"\s+", " ", re.sub(r"[^\u0980-\u09FF\s।,!?০-৯]", " ", line[pos:])).strip()
    if len(re.findall(r"[\u0980-\u09FF]", tail_bn)) >= 2:
        parts.append(("bn", tail_bn))
    return parts


def build_segments_from_doc_text(doc_text):
    raw_lines = [ln.strip() for ln in re.split(r"[\r\n]+", doc_text) if ln.strip()]
    segments = []
    for line in raw_lines:
        if set(line) <= set("=-═━*#_"):
            continue
        last_tok = ""
        for item in _split_line_into_speech_parts(line):
            if item[0] == "en":
                last_tok = item[2]
                segments.append({"lang": "en", "text": item[1], "target_number": item[2]})
            else:
                segments.append({"lang": "bn", "text": item[1], "target_number": last_tok})
    if not segments:
        segments.append({"lang": "bn", "text": f"আজ {TODAY_STR} ভুটান লটারি {SLOT} রেজাল্ট।", "target_number": ""})
    return segments[:120]


async def _synth_one_segment(sem, idx, seg):
    out_path = f"seg_{idx}.mp3"
    text = str(seg.get("text", "")).strip()
    lang = seg.get("lang", "bn")
    voices = ["en-IN-PrabhatNeural", "en-US-GuyNeural"] if lang == "en" else ["bn-IN-BashkarNeural", "bn-BD-PradeepNeural"]

    async with sem:
        for v in voices:
            try:
                comm = edge_tts.Communicate(text=text, voice=v, rate="-4%")
                await asyncio.wait_for(comm.save(out_path), timeout=15)
                if os.path.exists(out_path) and os.path.getsize(out_path) > 200:
                    return idx, out_path, True
            except Exception:
                continue
    return idx, out_path, False


async def _synth_all_segments(segments):
    sem = asyncio.Semaphore(6)
    tasks = [_synth_one_segment(sem, i, seg) for i, seg in enumerate(segments)]
    return await asyncio.gather(*tasks)


def generate_synced_voiceover_from_doc(doc_text):
    set_step(3, "running")
    segments = build_segments_from_doc_text(doc_text)
    log(f"সমান্তরালভাবে {len(segments)}টি ভয়েস সেগমেন্ট তৈরি হচ্ছে...")

    results = asyncio.run(_synth_all_segments(segments))
    timeline, audio_clips, current_time = [], [], 0.0

    for idx, out_path, ok in results:
        seg = segments[idx]
        if ok:
            clip = AudioFileClip(out_path)
        else:
            dur_s = 0.6 if seg.get("lang") == "en" else 0.4
            clip = AudioArrayClip(np.zeros((int(24000 * dur_s), 2), dtype=np.float32), fps=24000)

        dur = max(0.2, clip.duration)
        audio_clips.append(clip)
        timeline.append({
            "start": current_time,
            "end": current_time + dur,
            "target_number": seg.get("target_number", ""),
            "lang": seg.get("lang", "bn"),
            "text": seg.get("text", ""),
        })
        current_time += dur

    final_audio_path = "voiceover_from_doc.mp3"
    combined_audio = concatenate_audioclips(audio_clips)
    combined_audio.write_audiofile(final_audio_path, fps=24000, logger=None)
    for c in audio_clips:
        c.close()
    combined_audio.close()

    log(f"সিঙ্কড ভয়েস তৈরি সম্পন্ন ({current_time:.1f} সেকেন্ড)।")
    set_step(3, "done")
    return final_audio_path, timeline


def find_matching_box(target_number, pdf_words, used_indices):
    if not target_number:
        return None
    clean_target = re.sub(r"[^A-Za-z0-9]", "", target_number).upper()
    digits_only = re.sub(r"\D", "", target_number)

    for i, w in enumerate(pdf_words):
        if i not in used_indices and clean_target and re.sub(r"[^A-Za-z0-9]", "", w["text"]).upper() == clean_target:
            used_indices.add(i)
            return w["box"]

    if len(digits_only) >= 4:
        for i, w in enumerate(pdf_words):
            if i not in used_indices and re.sub(r"\D", "", w["text"]) == digits_only:
                used_indices.add(i)
                return w["box"]
    return None


def create_synced_video(pdf_path, audio_path, timeline):
    set_step(4, "running")
    W, H = 1920, 1080
    doc = pymupdf.open(pdf_path)

    page_images, pdf_words, y_offset = [], [], 0
    for page in doc:
        scale = W / page.rect.width
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        if img.width != W:
            img = img.resize((W, int(img.height * (W / img.width))), Image.Resampling.LANCZOS)
        page_images.append(img)

        for w in page.get_text("words")[:4000]:
            if len(w) < 5:
                continue
            x0, y0, x1, y1, text = w[0], w[1], w[2], w[3], str(w[4])
            if re.search(r"\d{4,}", text):
                bx0, by0 = max(0, int(x0 * scale)), max(0, int(y0 * scale) + y_offset)
                bx1, by1 = min(W, int(x1 * scale)), int(y1 * scale) + y_offset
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
    for item in timeline:
        item["box"] = find_matching_box(item["target_number"], pdf_words, used_indices)

    audio_clip = AudioFileClip(audio_path)
    duration = audio_clip.duration + 0.5
    fps = 24
    total_frames = int(duration * fps) + 2

    raw_scrolls = np.zeros(total_frames, dtype=np.float64)
    frame_boxes = [None] * total_frames
    last_scroll = 0.0

    for fi in range(total_frames):
        t = fi / fps
        active = next((it for it in timeline if it["start"] <= t < it["end"]), None)
        if active:
            box = active["box"]
            frame_boxes[fi] = box if active.get("lang") == "en" else None
            if box:
                last_scroll = min(max(((box[1] + box[3]) / 2.0) - H * 0.46, 0.0), float(max_scroll))
        raw_scrolls[fi] = last_scroll

    win = max(1, int(fps * 0.7))
    smooth_scrolls = np.convolve(np.pad(raw_scrolls, (win // 2, win - 1 - win // 2), mode="edge"), np.ones(win) / win, mode="valid")

    row_tint = np.array([255, 245, 157], dtype=np.float32)
    box_tint = np.array([255, 235, 59], dtype=np.float32)
    border_color = np.array([229, 57, 53], dtype=np.uint8)

    def make_frame(t):
        fi = min(int(t * fps), total_frames - 1)
        scroll_y = min(max(int(round(smooth_scrolls[fi])), 0), max_scroll)
        frame = base_np[scroll_y:scroll_y + H, 0:W].copy()
        box = frame_boxes[fi]
        if box:
            bx0, by0, bx1, by1 = box
            sx0, sx1 = max(0, bx0 - 12), min(W, bx1 + 12)
            sy0, sy1 = max(0, (by0 - scroll_y) - 8), min(H, (by1 - scroll_y) + 8)
            if sy1 > sy0 and sx1 > sx0:
                ry0, ry1 = max(0, sy0 - 4), min(H, sy1 + 4)
                frame[ry0:ry1, :] = (frame[ry0:ry1, :].astype(np.float32) * 0.86 + row_tint * 0.14).astype(np.uint8)
                frame[sy0:sy1, sx0:sx1] = (frame[sy0:sy1, sx0:sx1].astype(np.float32) * 0.55 + box_tint * 0.45).astype(np.uint8)
                bw = 7
                outer_color = np.array([120, 0, 0], dtype=np.uint8)
                oy0, oy1 = max(0, sy0 - 3), min(H, sy1 + 3)
                ox0, ox1 = max(0, sx0 - 3), min(W, sx1 + 3)
                if oy1 > oy0 and ox1 > ox0:
                    frame[oy0:min(oy0 + 2, oy1), ox0:ox1] = outer_color
                    frame[max(oy1 - 2, oy0):oy1, ox0:ox1] = outer_color
                frame[sy0:min(sy0 + bw, sy1), sx0:sx1] = border_color
                frame[max(sy1 - bw, sy0):sy1, sx0:sx1] = border_color
                frame[sy0:sy1, sx0:min(sx0 + bw, sx1)] = border_color
                frame[sy0:sy1, max(sx1 - bw, sx0):sx1] = border_color
        return frame

    out_path = "bhutan_lottery_video.mp4"
    video = VideoClip(make_frame, duration=duration).set_audio(audio_clip)
    video.write_videofile(out_path, fps=fps, codec="libx264", audio_codec="aac", preset="ultrafast", logger=None)
    video.close()
    audio_clip.close()

    set_step(4, "done")
    return out_path


def upload_to_youtube(creds, video_path, seo):
    set_step(5, "running")
    if not os.path.exists(video_path) or os.path.getsize(video_path) == 0:
        raise RuntimeError("আপলোড করার মতো ভিডিও ফাইল তৈরি হয়নি বা সাইজ 0 বাইট।")

    youtube = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": seo.get("yt_title", f"Bhutan Lottery Result Today {TODAY_STR} {SLOT}")[:100],
            "description": seo.get("yt_description", ""),
            "tags": seo.get("yt_tags", []),
            "categoryId": "25",
            "defaultLanguage": "bn",
            "defaultAudioLanguage": "bn",
        },
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(video_path, chunksize=5 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            log(f"YouTube আপলোড: {int(status.progress() * 100)}%")

    video_id = response.get("id")
    if not video_id:
        raise RuntimeError(f"YouTube ভিডিও ID ফেরত দেয়নি: {response}")

    yt_url = f"https://www.youtube.com/watch?v={video_id}"
    status_data["youtube_url"] = yt_url
    log(f"YouTube আপলোড সম্পন্ন: {yt_url}")
    set_step(5, "done")
    return yt_url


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
