import os
import re
import json
import wave
import fitz  # PyMuPDF
import requests
from datetime import datetime, timezone, timedelta
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw
from moviepy.editor import ImageClip, AudioFileClip, concatenate_videoclips
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ---------- কনফিগারেশন ----------
IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime.now(IST)
TODAY_STR = NOW.strftime("%d-%m-%Y")
SLOT = os.getenv("LOTTERY_SLOT", "11:55AM")  # 11:55AM, 4PM, 6PM
SOURCE_URL = "https://www.kanchenjungalottery.com/today-result"
DOC_ID = os.getenv("GOOGLE_DOC_ID", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

STATUS_FILE = "dashboard/status.json"
os.makedirs("dashboard", exist_ok=True)
os.makedirs("work", exist_ok=True)

status_data = {
    "lottery_name": "Bhutan Kanchenjunga Lottery",
    "source_url": SOURCE_URL,
    "date": TODAY_STR,
    "slot": SLOT,
    "updated_at": NOW.strftime("%I:%M:%S %p IST"),
    "overall_status": "RUNNING",
    "current_step": 1,
    "youtube_url": "",
    "pdf_url": "",
    "steps": [
        {"id": 1, "name": "অফিসিয়াল PDF ডাউনলোড", "state": "running"},
        {"id": 2, "name": "Google Docs আপডেট", "state": "pending"},
        {"id": 3, "name": "AI বাংলা ভয়েস তৈরি", "state": "pending"},
        {"id": 4, "name": "16:9 জুম ও হাইলাইট ভিডিও", "state": "pending"},
        {"id": 5, "name": "YouTube SEO আপলোড", "state": "pending"},
    ],
    "logs": []
}

def update_status(step_id=None, state=None, log_msg=None, overall=None, yt_url=None, pdf_url=None):
    status_data["updated_at"] = datetime.now(IST).strftime("%I:%M:%S %p IST")
    if step_id:
        status_data["current_step"] = step_id
        for s in status_data["steps"]:
            if s["id"] == step_id and state:
                s["state"] = state
    if log_msg:
        ts = datetime.now(IST).strftime("%H:%M:%S")
        status_data["logs"].append(f"[{ts}] {log_msg}")
        print(f"[{ts}] {log_msg}")
    if overall:
        status_data["overall_status"] = overall
    if yt_url:
        status_data["youtube_url"] = yt_url
    if pdf_url:
        status_data["pdf_url"] = pdf_url
    with open(STATUS_FILE, "w", encoding="utf-8") as f:
        json.dump(status_data, f, ensure_ascii=False, indent=2)

# ---------- ধাপ ১: শুধুমাত্র kanchenjungalottery.com/today-result থেকে "PDF File" লিংক ডাউনলোড ----------
def download_bhutan_pdf():
    update_status(1, "running", f"অফিসিয়াল পেজ ভিজিট করা হচ্ছে: {SOURCE_URL} (স্লট: {SLOT})")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Referer": "https://www.kanchenjungalottery.com/"
    }
    resp = requests.get(SOURCE_URL, headers=headers, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    slot_keywords = {
        "11:55AM": ["11:55", "11.55", "1155", "morning", "mr"],
        "4PM": ["4:00", "4.00", "04:00", "4pm", "4 pm", "day", "dy"],
        "6PM": ["6:00", "6.00", "06:00", "6pm", "6 pm", "evening", "ev", "8:00", "8pm"]
    }
    keys = slot_keywords.get(SLOT, [SLOT.lower()])

    # শুধুমাত্র এই পেজের "PDF File" লেখা লিংকগুলো সংগ্রহ করা
    pdf_candidates = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        link_text = " ".join(a.get_text(" ", strip=True).split()).lower()
        # আশেপাশের রো/কার্ডের টেক্সট চেক করা (যাতে স্লট চেনা যায়)
        parent_text = ""
        parent = a.find_parent(["tr", "div", "li", "section"])
        if parent:
            parent_text = " ".join(parent.get_text(" ", strip=True).split()).lower()

        is_pdf_file_btn = ("pdf file" in link_text) or ("pdf" in link_text and ".pdf" in href.lower()) or (".pdf" in href.lower())
        if is_pdf_file_btn:
            full_url = href if href.startswith("http") else requests.compat.urljoin(SOURCE_URL, href)
            pdf_candidates.append({
                "url": full_url,
                "link_text": link_text,
                "context": f"{link_text} {parent_text} {href.lower()}"
            })

    if not pdf_candidates:
        raise RuntimeError(f"{SOURCE_URL} পেজে কোনো 'PDF File' লিংক পাওয়া যায়নি।")

    selected_url = None
    # ১ম অগ্রাধিকার: যে লিংকে "pdf file" লেখা আছে এবং স্লট ম্যাচ করছে
    for c in pdf_candidates:
        if "pdf file" in c["link_text"] and any(k in c["context"] for k in keys):
            selected_url = c["url"]
            break

    # ২য় অগ্রাধিকার: যেকোনো PDF লিংক যেখানে স্লট ম্যাচ করছে
    if not selected_url:
        for c in pdf_candidates:
            if any(k in c["context"] for k in keys):
                selected_url = c["url"]
                break

    # ৩য় অগ্রাধিকার: স্লট ইনডেক্স অনুযায়ী পেজের "PDF File" বাটন (11:55AM=0, 4PM=1, 6PM=2)
    if not selected_url:
        pdf_file_only = [c for c in pdf_candidates if "pdf file" in c["link_text"]] or pdf_candidates
        slot_index_map = {"11:55AM": 0, "4PM": 1, "6PM": 2}
        idx = slot_index_map.get(SLOT, 0)
        if idx < len(pdf_file_only):
            selected_url = pdf_file_only[idx]["url"]
        else:
            selected_url = pdf_file_only[0]["url"]

    update_status(1, "running", f"PDF File লিংক পাওয়া গেছে, ডাউনলোড হচ্ছে: {selected_url}", pdf_url=selected_url)
    pdf_resp = requests.get(selected_url, headers=headers, timeout=45)
    pdf_resp.raise_for_status()

    if not pdf_resp.content.startswith(b"%PDF"):
        raise RuntimeError(f"সঠিক %PDF ফাইল পাওয়া যায়নি: {selected_url}")

    pdf_path = "work/bhutan_result.pdf"
    with open(pdf_path, "wb") as f:
        f.write(pdf_resp.content)

    update_status(1, "done", f"ভুটান লটারির PDF সফলভাবে ডাউনলোড হয়েছে।", pdf_url=selected_url)
    return pdf_path

# ---------- Google OAuth ক্রেডেনশিয়াল ----------
def get_google_creds():
    return Credentials(
        token=None,
        refresh_token=os.environ["GOOGLE_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["GOOGLE_CLIENT_ID"],
        client_secret=os.environ["GOOGLE_CLIENT_SECRET"],
        scopes=[
            "https://www.googleapis.com/auth/documents",
            "https://www.googleapis.com/auth/youtube.upload"
        ]
    )

# ---------- ধাপ ২: PDF থেকে নম্বর পড়ে Google Docs টেম্পলেট আপডেট ----------
def extract_and_update_docs(pdf_path):
    update_status(2, "running", "PDF থেকে ভুটান লটারির নম্বর বের করা হচ্ছে...")
    doc = fitz.open(pdf_path)
    raw_text = "\n".join(page.get_text("text") for page in doc)
    doc.close()

    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = f"""
তুমি একজন পেশাদার বাংলা নিউজ প্রেজেন্টার। নিচের ভুটান কাঞ্চনজঙ্ঘা লটারি (Bhutan Kanchenjunga Lottery) রেজাল্ট PDF টেক্সট থেকে আজকের ({TODAY_STR}, {SLOT}) ১ম, ২য়, ৩য়, ৪র্থ, ৫ম ও অন্যান্য প্রধান পুরস্কারের নম্বরগুলো নির্ভুলভাবে বের করে একটি প্রাণবন্ত, পরিষ্কার বাংলা ভয়েসওভার স্ক্রিপ্ট লেখো।
শর্ত:
- শুধুমাত্র PDF-এ থাকা আসল নম্বরগুলোই বলবে, কোনো কাল্পনিক নম্বর দেবে না।
- কোনো মার্কডাউন, বুলেট বা স্টার (*) চিহ্ন ব্যবহার করবে না, শুধু স্বাভাবিক পাঠযোগ্য বাংলা বাক্য লিখবে।

PDF টেক্সট:
{raw_text[:5000]}
"""
    res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
    bangla_script = res.text.strip()

    if DOC_ID:
        creds = get_google_creds()
        docs_service = build("docs", "v1", credentials=creds)
        doc_info = docs_service.documents().get(documentId=DOC_ID).execute()
        end_index = doc_info["body"]["content"][-1]["endIndex"] - 1

        requests_body = []
        if end_index > 1:
            requests_body.append({
                "deleteContentRange": {"range": {"startIndex": 1, "endIndex": end_index}}
            })
        requests_body.append({
            "insertText": {
                "location": {"index": 1},
                "text": f"ভুটান কাঞ্চনজঙ্ঘা লটারি রেজাল্ট\nতারিখ: {TODAY_STR} | স্লট: {SLOT}\n\n{bangla_script}"
            }
        })
        docs_service.documents().batchUpdate(documentId=DOC_ID, body={"requests": requests_body}).execute()
        update_status(2, "done", "Google Docs টেম্পলেট সফলভাবে আপডেট হয়েছে।")
    else:
        update_status(2, "done", "GOOGLE_DOC_ID দেওয়া নেই, স্ক্রিপ্ট মেমোরিতে সংরক্ষিত।")

    return bangla_script

# ---------- ধাপ ৩: Google AI Studio (Algenib) বাংলা ভয়েস তৈরি ----------
def generate_voice(script_text):
    update_status(3, "running", "Google AI Studio (Algenib ভয়েস) দিয়ে বাংলা অডিও তৈরি হচ্ছে...")
    client = genai.Client(api_key=GEMINI_API_KEY)
    response = client.models.generate_content(
        model="gemini-2.5-flash-preview-tts",
        contents=script_text,
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Algenib")
                )
            )
        )
    )
    audio_bytes = response.candidates[0].content.parts[0].inline_data.data
    wav_path = "work/voice.wav"
    with wave.open(wav_path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(audio_bytes)

    update_status(3, "done", "বাংলা ভয়েসওভার সফলভাবে তৈরি হয়েছে।")
    return wav_path

# ---------- ধাপ ৪: PDF -> JPG ও 16:9 ফুল-স্ক্রিন জুম/হাইলাইট ভিডিও ----------
def build_highlighted_video(pdf_path, wav_path):
    update_status(4, "running", "PDF থেকে JPG কনভার্ট এবং 16:9 ফুল-স্ক্রিন হাইলাইট ভিডিও তৈরি হচ্ছে...")
    doc = fitz.open(pdf_path)
    page = doc[0]
    pix = page.get_pixmap(dpi=250)
    jpg_path = "work/bhutan_result.jpg"
    pix.save(jpg_path)
    doc.close()

    base_img = Image.open(jpg_path).convert("RGBA")
    w, h = base_img.size

    audio = AudioFileClip(wav_path)
    total_dur = audio.duration
    seg_count = 5
    seg_dur = total_dur / seg_count
    clips = []

    for i in range(seg_count):
        y_start = int((h / seg_count) * i)
        crop_h = int(w * 9 / 16)
        if y_start + crop_h > h:
            y_start = max(0, h - crop_h)

        frame = base_img.copy()
        overlay = Image.new("RGBA", frame.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)

        box_top = int((h / seg_count) * i) + 10
        box_bottom = int((h / seg_count) * (i + 1)) - 10
        draw.rectangle(
            [20, box_top, w - 20, box_bottom],
            fill=(255, 230, 0, 55),
            outline=(255, 200, 0, 235),
            width=8
        )
        highlighted = Image.alpha_composite(frame, overlay).convert("RGB")

        cropped = highlighted.crop((0, y_start, w, min(h, y_start + crop_h)))
        resized = cropped.resize((1920, 1080), Image.Resampling.LANCZOS)
        frame_file = f"work/frame_{i}.jpg"
        resized.save(frame_file, quality=92)
        clips.append(ImageClip(frame_file).set_duration(seg_dur))

    video = concatenate_videoclips(clips, method="compose").set_audio(audio)
    out_video = "work/bhutan_final_16x9.mp4"
    video.write_videofile(out_video, fps=24, codec="libx264", audio_codec="aac", logger=None)
    audio.close()
    video.close()

    update_status(4, "done", "16:9 ফুল-স্ক্রিন জুম ও হাইলাইট ভিডিও তৈরি সম্পন্ন।")
    return out_video

# ---------- ধাপ ৫: YouTube অটো আপলোড + প্রিমিয়াম SEO ----------
def upload_to_youtube(video_path):
    update_status(5, "running", "প্রিমিয়াম SEO টাইটেল, ডেসক্রিপশন ও ট্যাগসহ YouTube-এ আপলোড হচ্ছে...")
    creds = get_google_creds()
    yt = build("youtube", "v3", credentials=creds)

    title = f"Bhutan Lottery Result Today {TODAY_STR} {SLOT} | Kanchenjunga Lottery Result Live"
    description = f"""🎯 ভুটান কাঞ্চনজঙ্ঘা লটারি রেজাল্ট আজকের ({TODAY_STR} - {SLOT}) সম্পূর্ণ হাইলাইট ও বাংলা ভয়েসসহ!

📌 এই ভিডিওতে যা থাকছে:
✅ {TODAY_STR} তারিখের {SLOT} ভুটান লটারির ১ম থেকে শেষ পুরস্কারের সম্পূর্ণ তালিকা
✅ পরিষ্কার 16:9 ফুল-স্ক্রিন জুম হাইলাইট এবং বাংলা অডিও পাঠ
✅ অফিসিয়াল ওয়েবসাইট থেকে সরাসরি সংগৃহীত নির্ভুল রেজাল্ট

⚠️ ডিসক্লেমার: এই ভিডিওটি শুধুমাত্র তথ্যের উদ্দেশ্যে তৈরি। পুরস্কারের টাকা দাবি করার আগে অবশ্যই অফিসিয়াল গেজেটের সাথে নম্বর মিলিয়ে নেবেন।

#BhutanLotteryResult #KanchenjungaLottery #LotteryResultToday #{SLOT.replace(':','')}Lottery #BanglaLotteryResult
"""
    tags = [
        "bhutan lottery result today",
        f"bhutan lottery {TODAY_STR}",
        f"kanchenjunga lottery result {SLOT}",
        "kanchenjunga lottery today",
        "ভুটান লটারি রেজাল্ট",
        "কাঞ্চনজঙ্ঘা লটারি রেজাল্ট",
        "আজকের লটারি রেজাল্ট",
        "bhutan state lottery live"
    ]

    body = {
        "snippet": {
            "title": title[:100],
            "description": description,
            "tags": tags,
            "categoryId": "25"
        },
        "status": {"privacyStatus": "public"}
    }

    media = MediaFileUpload(video_path, chunksize=-1, resumable=True, mimetype="video/mp4")
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    response = req.execute()
    vid_url = f"https://youtu.be/{response['id']}"
    update_status(5, "done", f"YouTube আপলোড সফল! লিংক: {vid_url}", overall="SUCCESS", yt_url=vid_url)

# ---------- মেইন রানার ----------
if __name__ == "__main__":
    try:
        pdf = download_bhutan_pdf()
        script = extract_and_update_docs(pdf)
        voice = generate_voice(script)
        video = build_highlighted_video(pdf, voice)
        upload_to_youtube(video)
    except Exception as e:
        update_status(log_msg=f"ত্রুটি: {str(e)}", overall="ERROR")
        raise
