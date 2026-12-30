import os
import sys
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload


def main():
    required = ["GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN"]
    missing = [k for k in required if not os.environ.get(k, "").strip()]
    if missing:
        print(f"Skipping YouTube upload; missing secrets: {', '.join(missing)}")
        return

    video_path = sys.argv[1] if len(sys.argv) > 1 else "bhutan_lottery_video.mp4"
    title = sys.argv[2] if len(sys.argv) > 2 else "ভুটান লটারি রেজাল্ট আপডেট"
    description = sys.argv[3] if len(sys.argv) > 3 else "স্বয়ংক্রিয়ভাবে আপডেট হওয়া ভুটান লটারি রেজাল্ট।"

    if not os.path.exists(video_path):
        raise FileNotFoundError(f"Video not found: {video_path}")

    creds = Credentials(
        token=None,
        refresh_token=os.environ["GOOGLE_REFRESH_TOKEN"].strip(),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["GOOGLE_CLIENT_ID"].strip(),
        client_secret=os.environ["GOOGLE_CLIENT_SECRET"].strip(),
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    youtube = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": title[:100],
            "description": description,
            "categoryId": "24",
        },
        "status": {"privacyStatus": "unlisted"},
    }
    media = MediaFileUpload(video_path, chunksize=-1, resumable=True)
    req = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    res = None
    while res is None:
        _, res = req.next_chunk()
    print(f"Uploaded Video ID: {res.get('id')}")


if __name__ == "__main__":
    main()
