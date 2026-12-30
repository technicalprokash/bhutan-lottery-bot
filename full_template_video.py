import os
import re
import sys
import json
import asyncio
import datetime
import subprocess

import pymupdf
import numpy as np
from PIL import Image
from moviepy.audio.AudioClip import AudioArrayClip
from moviepy.editor import AudioFileClip, VideoClip, concatenate_audioclips

try:
    import edge_tts
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "edge-tts"])
    import edge_tts

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SLOT = os.environ.get("LOTTERY_SLOT", "11:55AM").strip()
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
GOOGLE_REFRESH_TOKEN = os.environ.get("GOOGLE_REFRESH_TOKEN", "").strip()
GOOGLE_DOC_ID = os.environ.get("GOOGLE_DOC_ID", "").strip()
SKIP_UPLOAD = os.environ.get("SKIP_YOUTUBE_UPLOAD", "false").lower() == "true"

# আপনার টেম্পলেটের মূল কাঠামো (প্লেসহোল্ডার থাকলে বদলাবে, না থাকলে মূল লেখা রাখবে)
DEFAULT_TEMPLATE = """তো প্রিয় লটারি প্রেমীরা আপনাদেরকে স্বাগত লটারি সংবাদ ইউটিউব চ্যানেলে, {{DATE}} {{SLOT}} ভুটান লটারি রেজাল্ট নিয়ে আপনাদের সামনে চলে এসেছি. দয়া করে আপনারা মিলিয়ে নেবেন আপনাদের লাকি নাম্বার টা কি এই সিরিজে আছে কি ?

এখানে আপনারা প্রথম পুরস্কার দেখতে পাচ্ছেন {{FIRST_PRIZE}}, এই নাম্বারে প্রথম পুরস্কার হয়েছে। আপনাদের কাছে যদি এই নাম্বার থেকে থাকে তবে আপনারা আজকে কোটিপতি হয়ে যাবেন।

এবার দেখে নিন দ্বিতীয় পুরস্কারের ঘর অর্থাৎ ৯৫০০ টাকার ঘরে কোন কোন নাম্বার খেলেছে- {{SECOND_PRIZE}}

তৃতীয় পুরস্কার ৯০০০ টাকার ঘরে কোন কোন নাম্বার খেলেছে- {{THIRD_PRIZE}}

চতুর্থ পুরস্কার অর্থাৎ ৪০০ টাকার ঘর- {{FOURTH_PRIZE}}

পঞ্চম পুরস্কার অর্থাৎ ৩০০ টাকার ঘরে কোন কোন নাম্বার গুলি খেলেছে দেখে নেবেন- {{FIFTH_PRIZE}}

ষষ্ঠ পুরস্কার অর্থাৎ ১৩০ টাকার ঘরে সান্তনা পুরস্কার গুলি: {{SIXTH_PRIZE}}

তো আজকের এই নাম্বারগুলো যদি আপনাদের কাছে থাকে তবে আপনাদের খুবই খুশির দিন.. তবে লটারি কাটার আগে অবশ্যই কিন্তু আপনারা মনে রাখবেন টার্গেট নাম্বার বা মিডিল যদি সঠিক থাকে পুরস্কার পাওয়ার সম্ভাবনা বেশি থাকে যদিও লটারি খেলাটি সম্পূর্ণ ভাগ্যের উপর নির্ভরশীল তবে আপনারা প্রতিদিন লটারি কাটলে আর্থিক ঝুকিয়ে থাকতে পারে নমস্কার। ভালো থাকবেন। চ্যানেলটিকে সাবস্ক্রাইব করবেন আর ভিডিওটিকে ভালো লাগলে লাইক করবেন।"""

DEFAULT_RESULTS = """30 ডিসেম্বর 11:55 ভুটান লটারি
প্রথম পুরস্কার 91G 06831
দ্বিতীয় পুরস্কার ৯৫০০ - 02292, 05102, 13659, 22715, 23570, 49336, 54734, 61768, 84810, 90161
তৃতীয় পুরস্কার ৯০০০ - 12855, 16339, 27690, 33015, 56758, 57770, 63405, 64254, 72941, 93281
চতুর্থ পুরস্কার ৪০০ - 2483, 3352, 3622, 4695, 4766, 5452, 7314, 7545, 8275, 9644
পঞ্চম পুরস্কার ৩০০ - 0622, 2783, 2935, 4510, 4866, 5824, 6291, 7915, 8588, 9500
ষষ্ঠ পুরস্কার ১৩০ - 0187, 0203, 0277, 0326, 0559, 0702, 0934, 1008, 1172, 1220, 1231, 1319, 1420, 1424, 1599, 1619, 1818, 1967, 1981, 2391, 2409, 2518, 2521, 2569, 2705, 2720, 2765, 2803, 2896, 2989, 3121, 3201, 3441, 3574, 3665, 3793, 4149, 4170, 4207, 4298, 4300, 4422, 4484, 4489, 4548, 4668, 4711, 4724, 4726, 4800, 4825, 4865, 4907, 4997, 5024, 5299, 5362, 5517, 5704, 5714, 5753, 6082, 6124, 6271, 6296, 6328, 6428, 6542, 6585, 6745, 6807, 7037, 7057, 7099, 7101, 7151, 7232, 7266, 7323, 7537, 7708, 7826, 7973, 8276, 8308, 8408, 8497, 8614, 8686, 8933, 8946, 9172, 9192, 9224, 9479, 9593, 9676, 9726, 9981, 9999"""


def get_creds():
    if not (GOOGLE_REFRESH_TOKEN and GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET):
        return None
    return Credentials(
        token=None,
        refresh_token=GOOGLE_REFRESH_TOKEN,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
    )


def read_google_doc(creds):
    if not (creds and GOOGLE_DOC_ID):
        return ""
    try:
        docs = build("docs", "v1", credentials=creds)
        doc = docs.documents().get(documentId=GOOGLE_DOC_ID).execute()
        paras = []
        for el in doc.get("body", {}).get("content", []):
            p = el.get("paragraph")
            if not p:
                continue
            txt = "".join(e.get("textRun", {}).get("content", "") for e in p.get("elements", [])).strip()
            if txt:
                paras.append(txt)
        return "\n\n".join(paras)
    except Exception as e:
        print(f"Docs রিড স্কিপ: {e}")
        return ""


def parse_prizes(text):
    m1 = re.search(r"\b(\d{2}[A-Za-z]\s*\d{5})\b", text)
    first_prize = re.sub(r"\s+", " ", m1.group(1)).upper() if m1 else "91G 06831"
    second = third = fourth = fifth = sixth = []
    for ln in text.splitlines():
        nums = re.findall(r"\b\d{4,5}\b", ln)
        if not nums:
            continue
        if "দ্বিতীয়" in ln or "৯৫০০" in ln:
            second = [n for n in nums if len(n) == 5]
        elif "তৃতীয়" in ln or "৯০০০" in ln:
            third = [n for n in nums if len(n) == 5]
        elif "চতুর্থ" in ln or "৪০০" in ln:
            fourth = [n for n in nums if len(n) == 4]
        elif "পঞ্চম" in ln or "৩০০" in ln:
            fifth = [n for n in nums if len(n) == 4]
        elif "ষষ্ঠ" in ln or "১৩০" in ln or "সান্তনা" in ln:
            sixth = [n for n in nums if len(n) == 4]
    return {
        "{{DATE}}": "30 ডিসেম্বর",
        "{{SLOT}}": SLOT.replace("AM", " AM").replace("PM", " PM").strip(),
        "{{FIRST_PRIZE}}": first_prize,
        "{{SECOND_PRIZE}}": ", ".join(second),
        "{{THIRD_PRIZE}}": ", ".join(third),
        "{{FOURTH_PRIZE}}": ", ".join(fourth),
        "{{FIFTH_PRIZE}}": ", ".join(fifth),
        "{{SIXTH_PRIZE}}": ", ".join(sixth),
    }


def update_google_doc_inplace(creds, values):
    if not (creds and GOOGLE_DOC_ID):
        return False
    try:
        docs = build("docs", "v1", credentials=creds)
        reqs = [
            {"replaceAllText": {"containsText": {"text": k, "matchCase": True}, "replaceText": v}}
            for k, v in values.items()
        ]
        docs.documents().batchUpdate(documentId=GOOGLE_DOC_ID, body={"requests": reqs}).execute()
        print("Google Docs টেম্পলেট আপডেট হয়েছে।")
        return True
    except Exception as e:
        print(f"Docs আপডেট স্কিপ: {e}")
        return False


def build_spoken_chunks(template_text):
    # টেম্পলেটের প্রতিটি প্যারাগ্রাফ/বাক্য অক্ষত রেখে শুধু TTS-এর জন্য ছোট ভাগে ভাগ করে (ভয়েস না ভেঙে)
    chunks = []
    for para in [p.strip() for p in template_text.splitlines() if p.strip()]:
        parts = re.split(r"(?<=[।.?!])\s+", para)
        for part in parts:
            part = part.strip()
            if not part:
                continue
            if len(part) > 320:
                tokens = part.split(", ")
                buf = ""
                for tok in tokens:
                    candidate = f"{buf}, {tok}" if buf else tok
                    if len(candidate) > 320 and buf:
                        chunks.append(buf)
                        buf = tok
                    else:
                        buf = candidate
                if buf:
                    chunks.append(buf)
            else:
                chunks.append(part)
    return chunks


async def synth_chunk(sem, idx, text):
    out_mp3 = f"full_tpl_{idx:04d}.mp3"
    async with sem:
        for voice in ["bn-IN-BashkarNeural", "bn-BD-PradeepNeural"]:
            try:
                comm = edge_tts.Communicate(text=text, voice=voice, rate="-3%")
                await asyncio.wait_for(comm.save(out_mp3), timeout=20)
                if os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 200:
                    return idx, out_mp3, True
            except Exception:
                continue
    return idx, out_mp3, False


def render_full_template_audio(template_text):
    chunks = build_spoken_chunks(template_text)
    sem = asyncio.Semaphore(4)
    async def _run_all():
        policy = asyncio.get_event_loop_policy()
        loop = asyncio.get_running_loop()
        policy.set_event_loop(loop)
        return await asyncio.gather(*(synth_chunk(sem, i, c) for i, c in enumerate(chunks)))

    results = asyncio.run(_run_all())

    clips = []
    for idx, mp3_path, ok in results:
        if ok:
            clips.append(AudioFileClip(mp3_path))
        else:
            clips.append(AudioArrayClip(np.zeros((int(24000 * 0.5), 2), dtype=np.float32), fps=24000))

    audio_path = "voiceover.mp3"
    merged = concatenate_audioclips(clips)
    merged.write_audiofile(audio_path, fps=24000, logger=None)
    for c in clips:
        c.close()
    merged.close()
    return audio_path


def load_image_canvas(W=1920, H=1080):
    imgs = []
    if os.path.exists("result.pdf"):
        doc = pymupdf.open("result.pdf")
        for page in doc:
            scale = W / page.rect.width
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            if im.width != W:
                im = im.resize((W, int(im.height * (W / im.width))), Image.Resampling.LANCZOS)
            imgs.append(im)
        doc.close()
    elif os.path.exists("lottery.png"):
        imgs.append(Image.open("lottery.png").convert("RGB").resize((W, H), Image.Resampling.LANCZOS))
    else:
        imgs.append(Image.new("RGB", (W, H), (22, 28, 48)))

    total_h = max(H, sum(i.height for i in imgs))
    canvas = Image.new("RGB", (W, total_h), (255, 255, 255))
    y = 0
    for i in imgs:
        canvas.paste(i, (0, y))
        y += i.height
    return np.array(canvas, dtype=np.uint8), total_h


def build_video_over_image(audio_path):
    W, H = 1920, 1080
    canvas_np, total_h = load_image_canvas(W, H)
    max_scroll = max(0, total_h - H)

    audio = AudioFileClip(audio_path)
    duration = audio.duration + 0.5
    fps = 24

    def make_frame(t):
        progress = min(max(t / max(duration, 0.1), 0.0), 1.0)
        sy = int(round(progress * max_scroll))
        return canvas_np[sy:sy + H, 0:W]

    out_mp4 = "bhutan_lottery_video.mp4"
    vid = VideoClip(make_frame, duration=duration).set_audio(audio)
    vid.write_videofile(out_mp4, fps=fps, codec="libx264", audio_codec="aac", preset="ultrafast", logger=None)
    vid.close()
    audio.close()
    return out_mp4


def upload_youtube(creds, video_path, values):
    if SKIP_UPLOAD or not creds:
        print("YouTube আপলোড স্কিপ করা হয়েছে।")
        return ""
    yt = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": f"Bhutan Lottery Result Today 30-12-2026 {SLOT} | 1st {values['{{FIRST_PRIZE}}']}"[:98],
            "description": f"আজকের ভুটান লটারি রেজাল্ট। ১ম পুরস্কার: {values['{{FIRST_PRIZE}}']}\n\n#BhutanLotteryResult #LotterySambad",
            "tags": ["Bhutan Lottery Result", "Lottery Sambad", "30-12-2026", SLOT],
            "categoryId": "25",
            "defaultLanguage": "bn",
            "defaultAudioLanguage": "bn",
        },
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(video_path, chunksize=5 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    url = f"https://www.youtube.com/watch?v={resp.get('id')}"
    print(f"YouTube আপলোড সম্পন্ন: {url}")
    return url


def main():
    creds = get_creds()
    source = open("result_text.txt", encoding="utf-8").read() if os.path.exists("result_text.txt") else DEFAULT_RESULTS
    values = parse_prizes(source)

    update_google_doc_inplace(creds, values)
    doc_text = read_google_doc(creds)
    base_text = doc_text if doc_text.strip() else DEFAULT_TEMPLATE

    final_template = base_text
    for k, v in values.items():
        final_template = final_template.replace(k, v)

    with open("final_template.txt", "w", encoding="utf-8") as f:
        f.write(final_template)

    audio_path = render_full_template_audio(final_template)
    video_path = build_video_over_image(audio_path)
    upload_youtube(creds, video_path, values)
    print(json.dumps({"status": "ok", "template": "final_template.txt", "audio": audio_path, "video": video_path}, ensure_ascii=False))


if __name__ == "__main__":
    main()
