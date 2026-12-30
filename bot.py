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
    for model_name in ["gemini-3.5-flash-lite", "gemini-2.5-flash", "gemini-2.5-flash-lite"]:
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
    raise RuntimeError("সব AI মডেলেই স্ক্রিপ্ট তৈরি ব্যর্থ হয়েছে।")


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
