#!/usr/bin/env python3
"""Download a single file from Google Drive into ~/.openclaw/media/inbound/.

Usage:
    drive_download.py <file_id_or_url>

Output (stdout): JSON {"path": "...", "name": "...", "mime": "...", "size_bytes": N}
On error: JSON {"error": "..."} on stdout, exit non-zero.
"""
import sys, os, json, re, io
from pathlib import Path

if len(sys.argv) < 2:
    print(json.dumps({"error": "usage: drive_download.py <file_id_or_url>"}))
    sys.exit(1)

raw = sys.argv[1]
m = re.search(r"/d/([a-zA-Z0-9_-]+)", raw) or re.search(r"id=([a-zA-Z0-9_-]+)", raw)
file_id = m.group(1) if m else raw

INBOX = Path(os.path.expanduser("~/.openclaw/media/inbound"))
INBOX.mkdir(parents=True, exist_ok=True)

CREDS_CANDIDATES = [
    os.environ.get("GDRIVE_CREDS_PATH", ""),
    os.path.expanduser("~/.transcribe/idev.json"),
    "$HOME/Projects/secrets/idev.json",
]
CREDS_PATH = next((p for p in CREDS_CANDIDATES if p and os.path.exists(p) and os.access(p, os.R_OK)), None)
if not CREDS_PATH:
    print(json.dumps({"error": "no readable Drive creds"}))
    sys.exit(2)

try:
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaIoBaseDownload
except ImportError:
    print(json.dumps({"error": "google-api-python-client not installed"}))
    sys.exit(3)

creds = Credentials.from_authorized_user_file(CREDS_PATH, ["https://www.googleapis.com/auth/drive"])
service = build("drive", "v3", credentials=creds)

meta = service.files().get(fileId=file_id, fields="id,name,mimeType,size").execute()
name = meta["name"]
mime = meta["mimeType"]
size = int(meta.get("size", 0))

safe_name = re.sub(r"[^a-zA-Zа-яА-Я0-9._-]", "_", name)
out_path = INBOX / f"drive_{file_id}_{safe_name}"

req = service.files().get_media(fileId=file_id)
sys.stderr.write(f"  downloading drive {file_id} ({mime}, {size//1024//1024}MB) → {out_path}\n")
sys.stderr.flush()
with open(out_path, "wb") as f:
    downloader = MediaIoBaseDownload(f, req, chunksize=10 * 1024 * 1024)
    done = False
    while not done:
        _, done = downloader.next_chunk()

print(json.dumps({"path": str(out_path), "name": name, "mime": mime, "size_bytes": size}, ensure_ascii=False))
