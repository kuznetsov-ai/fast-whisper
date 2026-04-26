#!/usr/bin/env python3
"""End-to-end transcribe orchestrator. Designed for headless invocation
(from Alice, Telegram bot, cron, etc).

Usage:
    orchestrator.py <audio_path> [candidate_name] [parent_folder_id]

Default candidate_name: "Кандидат"
Default parent_folder_id: YOUR_DRIVE_FOLDER_ID (Записи собесов с Заказчиками)

Pipeline:
    1. mlx-whisper  — transcribe audio (~92s/hour)
    2. process.py   — claude diarize + analyze (~60s)
    3. Drive upload — combined doc with analysis + transcript
    4. Print Drive URL to stdout (last line)

Stdout structure:
    Multiple log lines on stderr-like channel...
    Then on the last line: <Drive URL>

Caller should grab the last non-empty line of stdout as the URL.
On failure, prints "ERROR: <reason>" to stderr and exits non-zero.
"""
import sys, os, time, subprocess, warnings, json, datetime, re
from pathlib import Path

warnings.filterwarnings('ignore')

if len(sys.argv) < 2:
    print("usage: orchestrator.py <audio_path> [candidate_name] [parent_folder_id]", file=sys.stderr)
    sys.exit(1)

audio_path = Path(sys.argv[1]).expanduser().resolve()
candidate_name = sys.argv[2] if len(sys.argv) > 2 else "Кандидат"
parent_folder_id = sys.argv[3] if len(sys.argv) > 3 else "YOUR_DRIVE_FOLDER_ID"

if not audio_path.exists():
    print(f"ERROR: audio not found: {audio_path}", file=sys.stderr)
    sys.exit(1)

SCRIPTS_DIR = Path(__file__).parent
WORK_DIR = Path(f"/tmp/transcribe-cache/{audio_path.stem}-{int(time.time())}")
WORK_DIR.mkdir(parents=True, exist_ok=True)
basename = re.sub(r'[^a-zA-Zа-яА-Я0-9_-]', '_', audio_path.stem)

t0 = time.time()
print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] orchestrator start", file=sys.stderr)
print(f"audio: {audio_path}", file=sys.stderr)
print(f"candidate: {candidate_name}", file=sys.stderr)
print(f"work dir: {WORK_DIR}", file=sys.stderr)

print(f"\n[{datetime.datetime.now().strftime('%H:%M:%S')}] stage 1: mlx-whisper", file=sys.stderr)
t1 = time.time()
result = subprocess.run([
    "mlx_whisper", str(audio_path),
    "--model", "mlx-community/whisper-large-v3-turbo",
    "--language", "ru",
    "--condition-on-previous-text", "False",
    "--no-speech-threshold", "0.6",
    "--output-format", "json",
    "--output-dir", str(WORK_DIR),
    "--output-name", f"{basename}-mlx-only",
    "--verbose", "False",
], capture_output=True, text=True, timeout=1800)
if result.returncode != 0:
    print(f"ERROR: mlx-whisper failed: {result.stderr[:500]}", file=sys.stderr)
    sys.exit(2)
t_mlx = time.time() - t1
print(f"mlx-whisper done: {t_mlx:.1f}s", file=sys.stderr)

mlx_json = WORK_DIR / f"{basename}-mlx-only.json"
if not mlx_json.exists():
    print(f"ERROR: expected mlx output not found: {mlx_json}", file=sys.stderr)
    sys.exit(3)

print(f"\n[{datetime.datetime.now().strftime('%H:%M:%S')}] stage 2: claude diarize + analyze", file=sys.stderr)
t2 = time.time()
result = subprocess.run([
    "python3", str(SCRIPTS_DIR / "process.py"),
    str(mlx_json), str(WORK_DIR), candidate_name,
], capture_output=True, text=True, timeout=900)
if result.returncode != 0:
    print(f"ERROR: process.py failed: {result.stderr[:500]}\n{result.stdout[-2000:]}", file=sys.stderr)
    sys.exit(4)
t_process = time.time() - t2
print(f"process.py done: {t_process:.1f}s", file=sys.stderr)

analysis_md = WORK_DIR / f"{basename}-analysis.md"
diarized_txt = WORK_DIR / f"{basename}-diarized.txt"
if not analysis_md.exists() or not diarized_txt.exists():
    print(f"ERROR: process.py did not produce expected files", file=sys.stderr)
    sys.exit(5)

print(f"\n[{datetime.datetime.now().strftime('%H:%M:%S')}] stage 3: combine + upload to Drive", file=sys.stderr)
t3 = time.time()

combined = analysis_md.read_text(encoding='utf-8')
combined += "\n\n---\n\n# ПОЛНЫЙ ТРАНСКРИПТ\n\n"
combined += diarized_txt.read_text(encoding='utf-8')

doc_local = WORK_DIR / f"{basename}-doc.txt"
doc_local.write_text(combined, encoding='utf-8')

today = datetime.datetime.now().strftime('%d.%m.%Y')
doc_title = f"Транскрипт - {candidate_name} - {today}"

try:
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
except ImportError:
    print("ERROR: google-api-python-client not installed", file=sys.stderr)
    print("install: uv tool install --with google-api-python-client --with google-auth google-api-python-client", file=sys.stderr)
    sys.exit(6)

CREDS_CANDIDATES = [
    os.environ.get('GDRIVE_CREDS_PATH', ''),
    os.path.expanduser('~/.transcribe/idev.json'),
    '$HOME/Projects/secrets/idev.json',
]
CREDS_PATH = next((p for p in CREDS_CANDIDATES if p and os.path.exists(p) and os.access(p, os.R_OK)), None)
if not CREDS_PATH:
    print(f"ERROR: Drive creds not readable. Tried: {[p for p in CREDS_CANDIDATES if p]}", file=sys.stderr)
    sys.exit(7)

creds = Credentials.from_authorized_user_file(CREDS_PATH, ['https://www.googleapis.com/auth/drive'])
service = build('drive', 'v3', credentials=creds)

doc_meta = {
    'name': doc_title,
    'mimeType': 'application/vnd.google-apps.document',
    'parents': [parent_folder_id],
}
media = MediaFileUpload(str(doc_local), mimetype='text/plain')
uploaded = service.files().create(body=doc_meta, media_body=media, fields='id,webViewLink').execute()
t_upload = time.time() - t3
print(f"Drive upload done: {t_upload:.1f}s", file=sys.stderr)

t_total = time.time() - t0
print(f"\n[{datetime.datetime.now().strftime('%H:%M:%S')}] DONE — total: {t_total:.1f}s", file=sys.stderr)
print(f"  mlx-whisper:  {t_mlx:.1f}s", file=sys.stderr)
print(f"  process.py:   {t_process:.1f}s", file=sys.stderr)
print(f"  Drive upload: {t_upload:.1f}s", file=sys.stderr)
print(f"  doc title:    {doc_title}", file=sys.stderr)
print(f"\nДок: {uploaded['webViewLink']}", file=sys.stderr)

# Append to recent.jsonl so Alice can recover after sendMessage failures
RECENT_LOG = Path(os.path.expanduser("~/.transcribe/recent.jsonl"))
RECENT_LOG.parent.mkdir(parents=True, exist_ok=True)
entry = {
    "ts": datetime.datetime.now().isoformat(),
    "url": uploaded["webViewLink"],
    "doc_title": doc_title,
    "candidate": candidate_name,
    "audio_path": str(audio_path),
    "audio_basename": audio_path.name,
    "elapsed_seconds": round(t_total, 1),
}
with RECENT_LOG.open("a") as f:
    f.write(json.dumps(entry, ensure_ascii=False) + "\n")

print(uploaded['webViewLink'])
