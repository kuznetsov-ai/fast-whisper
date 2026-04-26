#!/usr/bin/env python3
"""Download audio/video from a Telegram chat into ~/.openclaw/media/inbound/.

Usage:
    tg_download.py <chat> [--message-id N] [--limit N] [--all-recent]
        <chat>          chat name, @username, or numeric id
        --message-id N  download media from a specific message id
        --limit N       download last N media messages (default 1)
        --all-recent    download all media from the last 24h

Auth: uses ~/.openclaw/telethon_session.session (already logged in as user).
API_ID/API_HASH from ~/Projects/secrets/secrets.md.

Output (stdout):
    JSON {"files": [{"path": "...", "msg_id": N, "date": "...", "duration": N, "mime": "..."}]}

Errors print to stderr, JSON {"error": "..."} on stdout, exit non-zero.
"""
import sys, os, asyncio, json, argparse, re
from pathlib import Path

API_ID = int(os.environ.get("TG_API_ID", "0"))
API_HASH = os.environ.get("TG_API_HASH", "")
SESSION = os.environ.get("TG_SESSION_PATH", os.path.expanduser("~/.transcribe/telegram_session"))
INBOX = Path(os.path.expanduser("~/.openclaw/media/inbound"))
INBOX.mkdir(parents=True, exist_ok=True)

try:
    from telethon import TelegramClient
    from telethon.tl.types import MessageMediaDocument
except ImportError:
    print(json.dumps({"error": "telethon not installed; pip install telethon"}))
    sys.exit(1)


def parse_chat(chat: str):
    """Convert string to int if numeric, else leave as-is for username/title."""
    s = chat.strip()
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    return s


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("chat", help="chat name / @username / numeric id")
    ap.add_argument("--message-id", type=int, default=None)
    ap.add_argument("--limit", type=int, default=1)
    ap.add_argument("--all-recent", action="store_true")
    args = ap.parse_args()

    chat = parse_chat(args.chat)
    client = TelegramClient(SESSION, API_ID, API_HASH)
    await client.connect()
    if not await client.is_user_authorized():
        print(json.dumps({"error": "session not authorized; re-login locally"}))
        await client.disconnect()
        sys.exit(2)

    files = []
    try:
        if args.message_id:
            msg = await client.get_messages(chat, ids=args.message_id)
            messages = [msg] if msg else []
        elif args.all_recent:
            from datetime import datetime, timedelta, timezone
            cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
            messages = []
            async for m in client.iter_messages(chat, limit=200):
                if m.date < cutoff:
                    break
                messages.append(m)
        else:
            messages = []
            async for m in client.iter_messages(chat, limit=50):
                if m.media and isinstance(m.media, MessageMediaDocument):
                    doc = m.media.document
                    if (doc.mime_type or "").startswith(("audio/", "video/")):
                        messages.append(m)
                        if len(messages) >= args.limit:
                            break

        for m in messages:
            if not (m.media and isinstance(m.media, MessageMediaDocument)):
                continue
            doc = m.media.document
            mime = doc.mime_type or ""
            if not (mime.startswith("audio/") or mime.startswith("video/")):
                continue
            ext = mime.split("/")[-1].split(";")[0]
            ext = {"x-matroska": "mkv", "quicktime": "mov", "ogg": "ogg", "mp4": "mp4", "mpeg": "mp3"}.get(ext, ext)
            duration = next((a.duration for a in doc.attributes if hasattr(a, "duration")), None)
            stamp = m.date.strftime("%Y%m%d_%H%M%S")
            fname = f"tg_{m.id}_{stamp}.{ext}"
            path = INBOX / fname
            sys.stderr.write(f"  downloading msg #{m.id} ({mime}, {doc.size//1024//1024}MB, {duration}s) → {path}\n")
            sys.stderr.flush()
            await client.download_media(m, str(path))
            files.append({
                "path": str(path),
                "msg_id": m.id,
                "date": m.date.isoformat(),
                "duration": duration,
                "mime": mime,
                "size_bytes": doc.size,
            })
    finally:
        await client.disconnect()

    print(json.dumps({"files": files}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
