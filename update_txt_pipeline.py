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


DEFAULT_TODAY_URL = "https://www.kanchenjungalottery.com/today-result"
SLOT_URLS = {
    "11:50AM": os.environ.get("PDF_URL_1150", os.environ.get("PDF_URL_1155", os.environ.get("LOTTERY_PDF_URL", DEFAULT_TODAY_URL))).strip() or DEFAULT_TODAY_URL,
    "4:00PM": os.environ.get("PDF_URL_4PM", DEFAULT_TODAY_URL).strip() or DEFAULT_TODAY_URL,
    "6:00PM": os.environ.get("PDF_URL_6PM", DEFAULT_TODAY_URL).strip() or DEFAULT_TODAY_URL,
    "8:00PM": os.environ.get("PDF_URL_8PM", DEFAULT_TODAY_URL).strip() or DEFAULT_TODAY_URL,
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



def discover_and_download_pdf(url, out_pdf="result.pdf"):
    if not url:
        return ""
    tmp_body = "source_fetch.bin"
    try:
        subprocess.check_call(["curl", "-fsSL", "-A", "Mozilla/5.0", "--max-time", "45", url, "-o", tmp_body])
        data = open(tmp_body, "rb").read()
        if data.startswith(b"%PDF"):
            open(out_pdf, "wb").write(data)
            return out_pdf
        html = data.decode("utf-8", errors="ignore")
        pdf_links = re.findall(r"https?://[^\s\"\x27<>]+\.pdf(?:\?[^\s\"\x27<>]*)?", html, flags=re.I)
        if not pdf_links:
            rel_links = re.findall(r"href=[\"\x27]([^\"\x27]*\.pdf[^\"\x27]*)[\"\x27]", html, flags=re.I)
            base = url.rsplit("/", 1)[0] + "/"
            pdf_links = [lk if lk.startswith("http") else base + lk.lstrip("/") for lk in rel_links]
        for cand in pdf_links:
            try:
                subprocess.check_call(["curl", "-fsSL", "-A", "Mozilla/5.0", "--max-time", "45", cand, "-o", out_pdf])
                if open(out_pdf, "rb").read(4) == b"%PDF":
                    print(f"Downloaded PDF: {cand}", flush=True)
                    return out_pdf
            except Exception:
                continue
    except Exception as e:
        print(f"PDF discovery failed: {e}", flush=True)
    return ""


def parse_srt_windows(srt_path="output.srt"):
    if not os.path.exists(srt_path):
        return []
    txt = open(srt_path, "r", encoding="utf-8").read()
    blocks = re.findall(
        r"(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})",
        txt,
    )
    wins = []
    for h1, m1, s1, ms1, h2, m2, s2, ms2 in blocks:
        t0 = int(h1) * 3600 + int(m1) * 60 + int(s1) + int(ms1) / 1000.0
        t1 = int(h2) * 3600 + int(m2) * 60 + int(s2) + int(ms2) / 1000.0
        if t1 > t0:
            wins.append((t0, t1))
    return wins


def download_slot_pdf(slot):
    url = SLOT_URLS.get(slot, "")
    if not url:
        return ""
    return discover_and_download_pdf(url, "result.pdf")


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


def build_video(audio_path, slot="AUTO"):
    from PIL import ImageDraw, ImageFilter

    W, H = 1920, 1080
    page_imgs = []
    if os.path.exists("result.pdf"):
        try:
            doc = pymupdf.open("result.pdf")
            for idx, page in enumerate(doc, start=1):
                scale = max(W / max(page.rect.width, 1), 2.2)
                pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                jpg_name = f"result_page_{idx}.jpg"
                im.save(jpg_name, "JPEG", quality=92)
                page_imgs.append(im)
            doc.close()
            print(f"Saved JPG pages: {len(page_imgs)}", flush=True)
        except Exception as e:
            print(f"PDF to JPG error: {e}", flush=True)

    if not page_imgs:
        fallback = Image.new("RGB", (W, H), (18, 24, 42))
        d = ImageDraw.Draw(fallback)
        d.rectangle([40, 40, W - 40, H - 40], outline=(255, 204, 0), width=8)
        page_imgs.append(fallback)

    # প্রতিটি পাতাকে 16:9 ফুল-জুম (cover) প্রস্থে স্কেল করে একটানা ক্যানভাসে সাজানো
    scaled_pages = []
    for im in page_imgs:
        target_h = max(H, int(round(im.height * (W / max(im.width, 1)))))
        scaled_pages.append(im.resize((W, target_h), Image.Resampling.LANCZOS))

    total_h = sum(im.height for im in scaled_pages)
    canvas = np.zeros((total_h, W, 3), dtype=np.uint8)
    y_cursor = 0
    band_ranges = []
    for im in scaled_pages:
        h = im.height
        canvas[y_cursor:y_cursor + h, 0:W] = np.array(im, dtype=np.uint8)
        step = max(360, H // 2)
        for by in range(y_cursor, y_cursor + h, step):
            band_ranges.append((by, min(y_cursor + h, by + step)))
        y_cursor += h

    audio = AudioFileClip(audio_path)
    duration = max(audio.duration + 0.5, 1.0)
    srt_wins = parse_srt_windows("output.srt")
    n_bands = max(1, len(band_ranges))

    def make_frame(t):
        if srt_wins:
            active_idx = 0
            for i, (t0, t1) in enumerate(srt_wins):
                if t0 <= t <= t1:
                    active_idx = i % n_bands
                    break
            else:
                active_idx = min(n_bands - 1, int((t / duration) * n_bands))
        else:
            active_idx = min(n_bands - 1, int((t / duration) * n_bands))

        by0, by1 = band_ranges[active_idx]
        center_y = (by0 + by1) // 2

        # 16:9 ফুল-জুম ক্রপ উইন্ডো (1.25x জুম অনুভূতি)
        crop_w = int(W / 1.18)
        crop_h = int(H / 1.18)
        cx = (W - crop_w) // 2
        cy = max(0, min(total_h - crop_h, center_y - crop_h // 2))
        crop_np = canvas[cy:cy + crop_h, cx:cx + crop_w]
        frame_img = Image.fromarray(crop_np).resize((W, H), Image.Resampling.LANCZOS)
        frame_np = np.array(frame_img, dtype=np.uint8)

        # হাইলাইট ব্যান্ড (মাঝের অংশ উজ্জ্বল, বাইরের অংশ সামান্য ডিম)
        band_top = max(80, int(((by0 - cy) / max(crop_h, 1)) * H))
        band_bot = min(H - 80, int(((by1 - cy) / max(crop_h, 1)) * H))
        if band_bot <= band_top + 60:
            band_top, band_bot = H // 4, (H * 3) // 4

        dimmed = (frame_np.astype(np.float32) * 0.62).astype(np.uint8)
        dimmed[band_top:band_bot, :, :] = frame_np[band_top:band_bot, :, :]

        # গোল্ডেন হাইলাইট বর্ডার ও স্লট ব্যাজ
        out_img = Image.fromarray(dimmed)
        draw = ImageDraw.Draw(out_img)
        draw.rectangle([16, band_top, W - 16, band_bot], outline=(255, 212, 0), width=10)
        draw.rectangle([28, 24, 540, 92], fill=(15, 23, 42), outline=(255, 212, 0), width=4)
        draw.text((48, 44), f"BHUTAN LOTTERY | {slot} | 16:9 ZOOM", fill=(255, 230, 90))
        return np.array(out_img, dtype=np.uint8)

    out_mp4 = "bhutan_lottery_video.mp4"
    base_vid = VideoClip(make_frame, duration=duration)
    vid = base_vid.with_audio(audio) if hasattr(base_vid, "with_audio") else base_vid.set_audio(audio)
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
    video_path = build_video(audio_path, slot)
    print(json.dumps({"status": "ok", "slot": slot, "audio": audio_path, "video": video_path}, ensure_ascii=False))


if __name__ == "__main__":
    main()
