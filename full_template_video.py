import os
import re
import sys
import json
import asyncio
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

# ভয়েস সেটিংস (সংবাদপাঠকের মতো স্বাভাবিক ও স্পষ্ট উচ্চারণের জন্য)
VOICE_PRIMARY = "bn-IN-BashkarNeural"
VOICE_FALLBACK = "bn-BD-PradeepNeural"
VOICE_RATE = "-2%"   # স্বাভাবিক খবরের গতি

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

def read_google_doc_full(creds):
    """Google Docs থেকে টেম্পলেটের প্রতিটি শব্দ (টেবিল ও প্যারাগ্রাফসহ) পড়ার চেষ্টা করে"""
    if not (creds and GOOGLE_DOC_ID):
        return ""
    try:
        docs = build("docs", "v1", credentials=creds)
        doc = docs.documents().get(documentId=GOOGLE_DOC_ID).execute()
        lines = []
        for el in doc.get("body", {}).get("content", []):
            if "paragraph" in el:
                txt = "".join(
                    e.get("textRun", {}).get("content", "")
                    for e in el["paragraph"].get("elements", [])
                ).strip()
                if txt:
                    lines.append(txt)
            elif "table" in el:
                for row in el["table"].get("tableRows", []):
                    for cell in row.get("tableCells", []):
                        for cel in cell.get("content", []):
                            if "paragraph" in cel:
                                txt = "".join(
                                    e.get("textRun", {}).get("content", "")
                                    for e in cel["paragraph"].get("elements", [])
                                ).strip()
                                if txt:
                                    lines.append(txt)
        full_text = "\n\n".join(lines)
        print(f"Google Docs থেকে মোট {len(full_text)} অক্ষর সফলভাবে পড়া হয়েছে।", flush=True)
        return full_text
    except Exception as e:
        print(f"⚠️ Google Docs রিড করা যায়নি ({e})। লোকাল ফাইল খোঁজা হচ্ছে...", flush=True)
        return ""

def load_template_text(creds):
    # ১. প্রথমে সরাসরি Google Docs থেকে পড়ার চেষ্টা
    doc_text = read_google_doc_full(creds)
    if doc_text.strip():
        return doc_text.strip()

    # ২. Docs না পারলে লোকাল final_template.txt বা my_template.txt থেকে পুরোটা পড়া
    for fname in ["my_template.txt", "final_template.txt"]:
        if os.path.exists(fname):
            txt = open(fname, "r", encoding="utf-8").read().strip()
            if txt:
                print(f"লোকাল ফাইল '{fname}' থেকে {len(txt)} অক্ষর পড়া হয়েছে।", flush=True)
                return txt

    raise RuntimeError("কোনো টেম্পলেট টেক্সট পাওয়া যায়নি! Google Docs অ্যাক্সেস বা my_template.txt নিশ্চিত করুন।")

def split_news_chunks(text, max_chars=220):
    """একটিও শব্দ বাদ না দিয়ে বাক্য ও কমা অনুযায়ী খবরের মতো স্বাভাবিক বিরতির চাঙ্ক তৈরি করে"""
    chunks = []
    for para in text.splitlines():
        para = para.strip()
        if not para:
            continue
        # বাক্য শেষ হওয়ার চিহ্ন দিয়ে ভাগ করা
        sentences = re.split(r"(?<=[।.?!])\s+", para)
        for s in sentences:
            s = s.strip()
            if not s:
                continue
            if len(s) <= max_chars:
                chunks.append((s, 0.35))  # বাক্যের পর ০.৩৫ সেকেন্ড বিরতি
            else:
                # লম্বা লাইন (যেমন নম্বরের তালিকা) কমা দিয়ে ভাগ করা
                parts = re.split(r",\s*", s)
                buf = ""
                for p in parts:
                    candidate = f"{buf}, {p}" if buf else p
                    if len(candidate) > max_chars and buf:
                        chunks.append((buf, 0.25))
                        buf = p
                    else:
                        buf = candidate
                if buf:
                    chunks.append((buf, 0.35))
        # প্যারাগ্রাফের পর একটু লম্বা বিরতি
        if chunks:
            last_txt, _ = chunks[-1]
            chunks[-1] = (last_txt, 0.65)
    return chunks

async def synth_one_with_retry(sem, idx, text):
    out_mp3 = f"news_part_{idx:04d}.mp3"
    async with sem:
        for attempt in range(3):
            voice = VOICE_PRIMARY if attempt < 2 else VOICE_FALLBACK
            try:
                comm = edge_tts.Communicate(text=text, voice=voice, rate=VOICE_RATE)
                await asyncio.wait_for(comm.save(out_mp3), timeout=30)
                if os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 300:
                    return idx, out_mp3, True
            except Exception as e:
                print(f"সেগমেন্ট {idx} চেষ্টা {attempt+1} ব্যর্থ ({e}), আবার চেষ্টা হচ্ছে...", flush=True)
                await asyncio.sleep(1.5)
    return idx, out_mp3, False

def build_full_news_audio(full_text):
    chunks = split_news_chunks(full_text)
    print(f"মোট {len(chunks)}টি অংশে সম্পূর্ণ টেম্পলেটটি সংবাদপাঠকের মতো রেকর্ড হচ্ছে...", flush=True)

    sem = asyncio.Semaphore(3)
    async def _run_all():
        tasks = [synth_one_with_retry(sem, i, txt) for i, (txt, _) in enumerate(chunks)]
        return await asyncio.gather(*tasks)

    results = asyncio.run(_run_all())

    clips = []
    failed_count = 0
    for idx, mp3_path, ok in results:
        _, pause_sec = chunks[idx]
        if ok:
            clips.append(AudioFileClip(mp3_path))
        else:
            failed_count += 1
            print(f"⚠️ অংশ {idx} তৈরি হয়নি, স্কিপ করা হলো: {chunks[idx][0][:40]}...", flush=True)
        # স্বাভাবিক শ্বাসের বিরতি যোগ করা
        if pause_sec > 0:
            clips.append(AudioArrayClip(np.zeros((int(24000 * pause_sec), 2), dtype=np.float32), fps=24000))

    audio_path = "voiceover.mp3"
    merged = concatenate_audioclips(clips)
    merged.write_audiofile(audio_path, fps=24000, logger=None)
    total_dur = merged.duration
    for c in clips:
        c.close()
    merged.close()

    # অস্থায়ী ফাইল পরিষ্কার
    for _, mp3_path, _ in results:
        if os.path.exists(mp3_path):
            os.remove(mp3_path)

    print(f"✅ সম্পূর্ণ অডিও তৈরি শেষ! মোট দৈর্ঘ্য: {total_dur:.1f} সেকেন্ড (ব্যর্থ অংশ: {failed_count}টি)", flush=True)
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

def build_video(audio_path):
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
    print(f"✅ ভিডিও তৈরি সম্পন্ন: {out_mp4}", flush=True)
    return out_mp4

def main():
    creds = get_creds()
    full_text = load_template_text(creds)
    with open("final_template.txt", "w", encoding="utf-8") as f:
        f.write(full_text)

    audio_path = build_full_news_audio(full_text)
    video_path = build_video(audio_path)
    print(json.dumps({"status": "ok", "chars_read": len(full_text), "audio": audio_path, "video": video_path}, ensure_ascii=False))

if __name__ == "__main__":
    main()
