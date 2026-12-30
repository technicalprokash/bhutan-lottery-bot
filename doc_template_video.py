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
try:
    from moviepy.editor import AudioFileClip, VideoClip, concatenate_audioclips
except ImportError:
    from moviepy import AudioFileClip, VideoClip, concatenate_audioclips

try:
    import edge_tts
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "edge-tts"])
    import edge_tts

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SLOT = os.environ.get("LOTTERY_SLOT", "11:55AM").strip()
DATE_LABEL = os.environ.get("LOTTERY_DATE_LABEL", "30 ডিসেম্বর").strip()
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
GOOGLE_REFRESH_TOKEN = os.environ.get("GOOGLE_REFRESH_TOKEN", "").strip()
GOOGLE_DOC_ID = os.environ.get("GOOGLE_DOC_ID", "").strip()
SKIP_UPLOAD = os.environ.get("SKIP_YOUTUBE_UPLOAD", "false").lower() == "true"

VOICE_PRIMARY = "bn-IN-BashkarNeural"
VOICE_FALLBACK = "bn-BD-PradeepNeural"
VOICE_RATE = "-2%"

DOC_TEMPLATE = """তো প্রিয় লটারি প্রেমীরা আপনাদেরকে স্বাগত লটারি সংবাদ ইউটিউব চ্যানেলে, {{DATE}} {{SLOT}} ভুটান লটারি রেজাল্ট নিয়ে আপনাদের সামনে চলে এসেছি। দয়া করে আপনারা মিলিয়ে নেবেন আপনাদের লাকি নাম্বারটা কি এই সিরিজে আছে কি?

এখানে আপনারা প্রথম পুরস্কার দেখতে পাচ্ছেন {{FIRST_PRIZE}}, এই নাম্বারে প্রথম পুরস্কার হয়েছে। আপনাদের কাছে যদি এই নাম্বার থেকে থাকে তবে আপনারা আজকে কোটিপতি হয়ে যাবেন।

এবার দেখে নিন দ্বিতীয় পুরস্কারের ঘর অর্থাৎ ৯৫০০ টাকার ঘরে কোন কোন নাম্বার খেলেছে- {{SECOND_PRIZE}}

তৃতীয় পুরস্কার ৯০০০ টাকার ঘরে কোন কোন নাম্বার খেলেছে- {{THIRD_PRIZE}}

চতুর্থ পুরস্কার অর্থাৎ ৪০০ টাকার ঘর- {{FOURTH_PRIZE}}

পঞ্চম পুরস্কার অর্থাৎ ৩০০ টাকার ঘরে কোন কোন নাম্বারগুলি খেলেছে দেখে নেবেন- {{FIFTH_PRIZE}}

ষষ্ঠ পুরস্কার অর্থাৎ ১৩০ টাকার ঘরে সান্তনা পুরস্কারগুলি: {{SIXTH_PRIZE}}

তো আজকের এই নাম্বারগুলো যদি আপনাদের কাছে থাকে তবে আপনাদের খুবই খুশির দিন। তবে লটারি কাটার আগে অবশ্যই মনে রাখবেন টার্গেট নাম্বার বা মিডিল যদি সঠিক থাকে পুরস্কার পাওয়ার সম্ভাবনা বেশি থাকে, যদিও লটারি খেলাটি সম্পূর্ণ ভাগ্যের উপর নির্ভরশীল। নমস্কার, ভালো থাকবেন। চ্যানেলটিকে সাবস্ক্রাইব করবেন আর ভিডিওটিকে ভালো লাগলে লাইক করবেন।"""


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


def extract_pdf_text(pdf_path="result.pdf"):
    if not os.path.exists(pdf_path):
        return ""
    doc = pymupdf.open(pdf_path)
    text = "\n".join(p.get_text("text") for p in doc)
    doc.close()
    return text


def parse_prizes(source_text):
    first_m = re.search(r"\b(\d{2}[A-Za-z]\s*\d{5})\b", source_text)
    first_prize = re.sub(r"\s+", " ", first_m.group(1)).upper() if first_m else "92C 98159"

    all_5 = re.findall(r"\b\d{5}\b", source_text)
    all_4 = re.findall(r"\b\d{4}\b", source_text)

    second = all_5[:10]
    third = all_5[10:20]
    fourth = all_4[:10]
    fifth = all_4[10:20]
    sixth = all_4[20:120]

    return {
        "{{DATE}}": DATE_LABEL,
        "{{SLOT}}": SLOT.replace("AM", " AM").replace("PM", " PM").strip(),
        "{{FIRST_PRIZE}}": first_prize,
        "{{SECOND_PRIZE}}": ", ".join(second) if second else "তালিকা ভিডিওতে দেখুন",
        "{{THIRD_PRIZE}}": ", ".join(third) if third else "তালিকা ভিডিওতে দেখুন",
        "{{FOURTH_PRIZE}}": ", ".join(fourth) if fourth else "তালিকা ভিডিওতে দেখুন",
        "{{FIFTH_PRIZE}}": ", ".join(fifth) if fifth else "তালিকা ভিডিওতে দেখুন",
        "{{SIXTH_PRIZE}}": ", ".join(sixth) if sixth else "তালিকা ভিডিওতে দেখুন",
    }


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
        print(f"Docs রিড স্কিপ: {e}", flush=True)
        return ""


def update_google_doc_placeholders(creds, values):
    if not (creds and GOOGLE_DOC_ID):
        return
    try:
        docs = build("docs", "v1", credentials=creds)
        reqs = [
            {"replaceAllText": {"containsText": {"text": k, "matchCase": True}, "replaceText": v}}
            for k, v in values.items()
        ]
        docs.documents().batchUpdate(documentId=GOOGLE_DOC_ID, body={"requests": reqs}).execute()
        print("Google Docs টেম্পলেটের প্লেসহোল্ডার আপডেট হয়েছে।", flush=True)
    except Exception as e:
        print(f"Docs আপডেট স্কিপ: {e}", flush=True)


def split_chunks(text, max_chars=240):
    chunks = []
    for para in [p.strip() for p in text.splitlines() if p.strip()]:
        sents = re.split(r"(?<=[।.?!])\s+", para)
        for s in sents:
            s = s.strip()
            if not s:
                continue
            if len(s) <= max_chars:
                chunks.append((s, 0.35))
            else:
                buf = ""
                for tok in s.split(", "):
                    cand = f"{buf}, {tok}" if buf else tok
                    if len(cand) > max_chars and buf:
                        chunks.append((buf, 0.25))
                        buf = tok
                    else:
                        buf = cand
                if buf:
                    chunks.append((buf, 0.35))
        if chunks:
            chunks[-1] = (chunks[-1][0], 0.65)
    return chunks


def fmt_srt(sec):
    ms = int(round((sec - int(sec)) * 1000))
    tot = int(sec)
    return f"{tot//3600:02d}:{(tot%3600)//60:02d}:{tot%60:02d},{ms:03d}"


async def synth_chunk(sem, idx, text):
    out_mp3 = f"doc_part_{idx:04d}.mp3"
    async with sem:
        for attempt in range(3):
            voice = VOICE_PRIMARY if attempt < 2 else VOICE_FALLBACK
            try:
                comm = edge_tts.Communicate(text=text, voice=voice, rate=VOICE_RATE)
                await asyncio.wait_for(comm.save(out_mp3), timeout=30)
                if os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 300:
                    return idx, out_mp3, True
            except Exception:
                await asyncio.sleep(1.0)
    return idx, out_mp3, False


def build_voice_and_srt(full_script):
    chunks = split_chunks(full_script)
    sem = asyncio.Semaphore(3)

    async def _run():
        return await asyncio.gather(*(synth_chunk(sem, i, t) for i, (t, _) in enumerate(chunks)))

    results = asyncio.run(_run())
    clips, srt_lines, cursor = [], [], 0.0
    for idx, mp3_path, ok in results:
        txt, pause = chunks[idx]
        if ok:
            clip = AudioFileClip(mp3_path)
            dur = max(0.25, clip.duration)
            clips.append(clip)
            srt_lines.append(f"{idx+1}\n{fmt_srt(cursor)} --> {fmt_srt(cursor+dur)}\n{txt}\n")
            cursor += dur
        if pause > 0:
            clips.append(AudioArrayClip(np.zeros((int(24000 * pause), 2), dtype=np.float32), fps=24000))
            cursor += pause

    with open("output.srt", "w", encoding="utf-8") as f:
        f.write("\n".join(srt_lines))

    audio_path = "voiceover.mp3"
    merged = concatenate_audioclips(clips)
    merged.write_audiofile(audio_path, fps=24000, logger=None)
    for c in clips:
        c.close()
    merged.close()
    for _, mp3_path, _ in results:
        if os.path.exists(mp3_path):
            os.remove(mp3_path)
    return audio_path


def build_video(audio_path):
    W, H = 1920, 1080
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
    if not imgs:
        imgs.append(Image.new("RGB", (W, H), (22, 28, 48)))

    total_h = max(H, sum(i.height for i in imgs))
    canvas = Image.new("RGB", (W, total_h), (255, 255, 255))
    y = 0
    for i in imgs:
        canvas.paste(i, (0, y))
        y += i.height
    canvas_np = np.array(canvas, dtype=np.uint8)
    max_scroll = max(0, total_h - H)

    audio = AudioFileClip(audio_path)
    duration = audio.duration + 0.5
    fps = 24

    def make_frame(t):
        progress = min(max(t / max(duration, 0.1), 0.0), 1.0)
        sy = int(round(progress * max_scroll))
        return canvas_np[sy:sy + H, 0:W]

    out_mp4 = "bhutan_lottery_video.mp4"
    base_vid = VideoClip(make_frame, duration=duration)
    vid = base_vid.with_audio(audio) if hasattr(base_vid, 'with_audio') else base_vid.set_audio(audio)
    vid.write_videofile(out_mp4, fps=fps, codec="libx264", audio_codec="aac", preset="ultrafast", logger=None)
    vid.close()
    audio.close()
    return out_mp4


def upload_youtube(creds, video_path, first_prize):
    if SKIP_UPLOAD or not creds:
        return ""
    yt = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": f"Bhutan Lottery Result Today 30.12.2026 | {SLOT} ({first_prize})"[:98],
            "description": f"{DATE_LABEL} {SLOT} ভুটান লটারি রেজাল্ট। ১ম পুরস্কার: {first_prize}\n\n#BhutanLotteryResult #LotterySambad",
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
    print(f"YouTube আপলোড সম্পন্ন: {url}", flush=True)
    return url


def main():
    creds = get_creds()
    pdf_text = extract_pdf_text("result.pdf")
    values = parse_prizes(pdf_text)

    update_google_doc_placeholders(creds, values)
    doc_text = read_google_doc(creds)
    template_src = doc_text if ("প্রথম পুরস্কার" in doc_text or "{{" in doc_text) else DOC_TEMPLATE

    final_script = template_src
    for k, v in values.items():
        final_script = final_script.replace(k, v)

    with open("final_template.txt", "w", encoding="utf-8") as f:
        f.write(final_script)

    audio_path = build_voice_and_srt(final_script)
    video_path = build_video(audio_path)
    upload_youtube(creds, video_path, values["{{FIRST_PRIZE}}"])
    print(json.dumps({"status": "ok", "srt": "output.srt", "audio": audio_path, "video": video_path}, ensure_ascii=False))


if __name__ == "__main__":
    main()
