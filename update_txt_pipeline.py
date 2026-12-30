import os
import re
import sys
import json
import asyncio
import subprocess
from datetime import datetime
from zoneinfo import ZoneInfo

import pymupdf
import numpy as np
from PIL import Image

try:
    from moviepy.editor import AudioFileClip, VideoClip, concatenate_audioclips
except ImportError:
    from moviepy import AudioFileClip, VideoClip, concatenate_audioclips

from moviepy.audio.AudioClip import AudioArrayClip

try:
    import edge_tts
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "edge-tts"])
    import edge_tts

IST = ZoneInfo("Asia/Kolkata")

SLOT_META = {
    "11:50AM": ("১১:৫০ AM", "ভুটান লটারি রেজাল্ট ১১:৫০ AM"),
    "4:00PM": ("৪:০০ PM", "ভুটান লটারি রেজাল্ট ৪:০০ PM"),
    "6:00PM": ("৬:০০ PM", "ভুটান লটারি রেজাল্ট ৬:০০ PM"),
    "8:00PM": ("৮:০০ PM", "ভুটান লটারি রেজাল্ট ৮:০০ PM"),
}


SLOT_URLS = {
    "11:50AM": os.environ.get("PDF_URL_1150", os.environ.get("PDF_URL_1155", os.environ.get("LOTTERY_PDF_URL", ""))).strip(),
    "4:00PM": os.environ.get("PDF_URL_4PM", "").strip(),
    "6:00PM": os.environ.get("PDF_URL_6PM", "").strip(),
    "8:00PM": os.environ.get("PDF_URL_8PM", "").strip(),
}

VOICE_PRIMARY = "bn-IN-BashkarNeural"
VOICE_FALLBACK = "bn-BD-PradeepNeural"
VOICE_RATE = "-2%"


def detect_slot_ist():
    forced = os.environ.get("LOTTERY_SLOT", "").strip()
    if forced in ("11:50AM", "4:00PM", "6:00PM", "8:00PM"):
        return forced
    now = datetime.now(IST)
    minutes = now.hour * 60 + now.minute
    if minutes < 14 * 60:
        return "11:50AM"
    if minutes < 17 * 60:
        return "4:00PM"
    if minutes < 19 * 60 + 15:
        return "6:00PM"
    return "8:00PM"


def download_slot_pdf(slot):
    url = SLOT_URLS.get(slot, "")
    if not url:
        return ""
    out_pdf = "result.pdf"
    try:
        subprocess.check_call(["curl", "-fsSL", "--max-time", "45", url, "-o", out_pdf])
        with open(out_pdf, "rb") as f:
            if f.read(4) == b"%PDF":
                return out_pdf
    except Exception as e:
        print(f"PDF ডাউনলোড স্কিপ ({slot}): {e}", flush=True)
    return ""


def extract_pdf_text(pdf_path="result.pdf"):
    if not os.path.exists(pdf_path):
        return ""
    try:
        doc = pymupdf.open(pdf_path)
        text = "\n".join(p.get_text("text") for p in doc)
        doc.close()
        return text
    except Exception:
        return ""


def parse_prizes(source_text):
    first_m = re.search(r"\b(\d{2}[A-Za-z]\s*\d{5})\b", source_text)
    first_prize = re.sub(r"\s+", " ", first_m.group(1)).upper() if first_m else None
    all_5 = re.findall(r"\b\d{5}\b", source_text)
    all_4 = re.findall(r"\b\d{4}\b", source_text)
    return {
        "first": first_prize,
        "second": ", ".join(all_5[:10]) if len(all_5) >= 10 else None,
        "third": ", ".join(all_5[10:20]) if len(all_5) >= 20 else None,
        "fourth": ", ".join(all_4[:10]) if len(all_4) >= 10 else None,
        "fifth": ", ".join(all_4[10:20]) if len(all_4) >= 20 else None,
        "sixth": ", ".join(all_4[20:120]) if len(all_4) > 20 else None,
    }


def update_txt_template(template_path, slot, date_label, prizes):
    if not os.path.exists(template_path):
        raise FileNotFoundError(f"{template_path} পাওয়া যায়নি")
    txt = open(template_path, "r", encoding="utf-8").read()
    txt = re.sub(r"\d{1,2}\s+[অ-হA-Za-z]+\s+\d{1,2}:\d{2}", f"{date_label} {slot.replace('AM','').replace('PM','')}", txt, count=1)
    txt = txt.replace("{{DATE}}", date_label).replace("{{SLOT}}", slot)
    if prizes["first"]:
        txt = re.sub(r"(প্রথম পুরস্কার[^\n]*?)(\d{2}[A-Za-z]\s*\d{5})", rf"\g<1>{prizes['first']}", txt, count=1)
    if prizes["second"]:
        txt = re.sub(r"(দ্বিতীয় পুরস্কার[^\n]*?-\s*)([^\n]+)", rf"\g<1>{prizes['second']}", txt, count=1)
    if prizes["third"]:
        txt = re.sub(r"(তৃতীয় পুরস্কার[^\n]*?-\s*)([^\n]+)", rf"\g<1>{prizes['third']}", txt, count=1)
    if prizes["fourth"]:
        txt = re.sub(r"(চতুর্থ পুরস্কার[^\n]*?-\s*)([^\n]+)", rf"\g<1>{prizes['fourth']}", txt, count=1)
    if prizes["fifth"]:
        txt = re.sub(r"(পঞ্চম পুরস্কার[^\n]*?-\s*)([^\n]+)", rf"\g<1>{prizes['fifth']}", txt, count=1)
    if prizes["sixth"]:
        txt = re.sub(r"(ষষ্ঠ পুরস্কার[^\n]*?:\s*)([^\n]+)", rf"\g<1>{prizes['sixth']}", txt, count=1)
    with open(template_path, "w", encoding="utf-8") as f:
        f.write(txt)
    with open("final_template.txt", "w", encoding="utf-8") as f:
        f.write(txt)
    return txt


def split_chunks(text, max_chars=240):
    chunks = []
    for para in [p.strip() for p in text.splitlines() if p.strip()]:
        for s in re.split(r"(?<=[।.?!])\s+", para):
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
    out_mp3 = f"txt_part_{idx:04d}.mp3"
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
        try:
            doc = pymupdf.open("result.pdf")
            for page in doc:
                scale = W / page.rect.width
                pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                if im.width != W:
                    im = im.resize((W, int(im.height * (W / im.width))), Image.Resampling.LANCZOS)
                imgs.append(im)
            doc.close()
        except Exception:
            pass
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
    def make_frame(t):
        progress = min(max(t / max(duration, 0.1), 0.0), 1.0)
        sy = int(round(progress * max_scroll))
        return canvas_np[sy:sy + H, 0:W]
    out_mp4 = "bhutan_lottery_video.mp4"
    vid = VideoClip(make_frame, duration=duration).set_audio(audio)
    vid.write_videofile(out_mp4, fps=24, codec="libx264", audio_codec="aac", preset="ultrafast", logger=None)
    vid.close()
    audio.close()
    return out_mp4


def main():
    now_ist = datetime.now(IST)
    slot = detect_slot_ist()
    date_label = os.environ.get("LOTTERY_DATE_LABEL", now_ist.strftime("%d %B")).strip()
    pdf_path = download_slot_pdf(slot)
    pdf_text = extract_pdf_text(pdf_path) if pdf_path else ""
    prizes = parse_prizes(pdf_text)
    template_file = "my_template.txt" if os.path.exists("my_template.txt") else "final_template.txt"
    full_script = update_txt_template(template_file, slot, date_label, prizes)
    audio_path = build_voice_and_srt(full_script)
    video_path = build_video(audio_path)
    print(json.dumps({"status": "ok", "slot": slot, "audio": audio_path, "video": video_path}, ensure_ascii=False))


if __name__ == "__main__":
    main()
