import os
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

TODAY_STR = datetime.datetime.now(IST).strftime("%d-%m-%Y")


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
        {"id": 4, "name": "16:9 জুম ও হাইলাইট ভিডিও", "state": "pending"},
        {"id": 5, "name": "YouTube SEO আপলোড", "state": "pending"},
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


# ---------- PDF টেক্সট এক্সট্রাক্ট ও Gemini 3.5 স্ক্রিপ্ট তৈরি ----------
def extract_pdf_text(pdf_path):
    doc = fitz.open(pdf_path)
    text = "\n".join(page.get_text("text") for page in doc)
    doc.close()
    return text.strip()


def generate_bangla_script_and_seo(client, pdf_text):
    prompt = f"""
তুমি একজন পেশাদার বাংলা সংবাদ পাঠক। নিচে আজকের ({TODAY_STR}) ভুটান (কাঞ্চনজঙ্ঘা) লটারির {SLOT} ড্র-এর PDF থেকে পাওয়া টেক্সট দেওয়া হলো:

{pdf_text[:3500]}

নিচের JSON ফরম্যাটে উত্তর দাও (অন্য কোনো লেখা দিও না):
{{
  "voice_script": "বাংলায় ৩০-৪৫ সেকেন্ডের স্পষ্ট ও আকর্ষণীয় রেজাল্ট ঘোষণার স্ক্রিপ্ট (১ম পুরস্কারের নম্বরসহ)।",
  "doc_summary": "Google Docs-এ সেভ করার জন্য তারিখ, স্লট ও প্রধান পুরস্কারের নম্বরগুলোর পরিষ্কার বাংলা তালিকা।",
  "yt_title": "YouTube-এর জন্য SEO ফ্রেন্ডলি বাংলা+ইংরেজি টাইটেল (১০০ অক্ষরের মধ্যে)",
  "yt_description": "YouTube ভিডিওর জন্য বিস্তারিত বাংলা ডেসক্রিপশন ও হ্যাশট্যাগ",
  "yt_tags": ["Bhutan Lottery Result", "Kanchenjunga Lottery", "Today Lottery Result", "ভুটান লটারি রেজাল্ট", "{TODAY_STR}", "{SLOT}"]
}}
"""
    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    return json.loads(response.text)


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

    # ১) প্রথমে Gemini Algenib TTS চেষ্টা করবে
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

    # ২) ব্যাকআপ: edge-tts দিয়ে প্রাকৃতিক বাংলা ভয়েস তৈরি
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


# ---------- ধাপ ৪: 16:9 জুম ও হাইলাইট ভিডিও তৈরি ----------
def create_zoom_video(pdf_path, audio_path):
    set_step(4, "running")
    log("PDF-কে হাই-রেজোলিউশন ছবিতে কনভার্ট করে 16:9 ভিডিও তৈরি হচ্ছে...")

    doc = fitz.open(pdf_path)
    page = doc[0]
    pix = page.get_pixmap(dpi=220)
    img_path = "result_page.jpg"
    pix.save(img_path)
    doc.close()

    W, H = 1920, 1080
    src_img = Image.open(img_path).convert("RGB")
    scale = min(W / src_img.width, H / src_img.height)
    new_w, new_h = int(src_img.width * scale), int(src_img.height * scale)
    resized = src_img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    canvas = Image.new("RGB", (W, H), (10, 25, 41))
    canvas.paste(resized, ((W - new_w) // 2, (H - new_h) // 2))
    base_np = np.array(canvas)

    audio_clip = AudioFileClip(audio_path)
    duration = max(10.0, audio_clip.duration + 1.0)

    def make_frame(t):
        zoom = 1.0 + 0.12 * (t / duration)
        crop_w = int(W / zoom)
        crop_h = int(H / zoom)
        x1 = (W - crop_w) // 2
        y1 = (H - crop_h) // 2
        cropped = Image.fromarray(base_np[y1:y1 + crop_h, x1:x1 + crop_w])
        return np.array(cropped.resize((W, H), Image.Resampling.BILINEAR))

    video = VideoClip(make_frame, duration=duration).set_audio(audio_clip)
    out_path = "bhutan_lottery_video.mp4"
    video.write_videofile(
        out_path,
        fps=24,
        codec="libx264",
        audio_codec="aac",
        preset="ultrafast",
        logger=None,
    )
    video.close()
    audio_clip.close()

    log("16:9 জুম ও হাইলাইট ভিডিও সফলভাবে তৈরি হয়েছে।")
    set_step(4, "done")
    return out_path


# ---------- ধাপ ৫: YouTube SEO আপলোড ----------
def upload_to_youtube(creds, video_path, seo):
    set_step(5, "running")
    log("YouTube চ্যানেলে ভিডিও আপলোড শুরু হয়েছে...")

    youtube = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": seo.get("yt_title", f"Bhutan Lottery Result Today {TODAY_STR} {SLOT}")[:100],
            "description": seo.get("yt_description", f"Bhutan Lottery Result {TODAY_STR} {SLOT}"),
            "tags": seo.get("yt_tags", ["Bhutan Lottery", "Today Result"]),
            "categoryId": "25",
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
