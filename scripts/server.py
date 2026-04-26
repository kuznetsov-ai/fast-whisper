#!/usr/bin/env python3
"""HTTP bridge for transcribe pipeline. Runs on host (not Docker) so
mlx-whisper has access to Apple Metal. Alice (openclaw in Docker) calls
this via host.docker.internal:9999.

Endpoints:
    POST /transcribe
        Source — one of (provide ONLY one):
          (a) {"audio_path": "<host abs path>"}
          (b) {"tg": {"chat": "<name|@username|id>", "message_id": <N (optional)>}}
          (c) {"drive": {"file_id_or_url": "<id or full Drive URL>"}}
        Optional: candidate_name, folder_id (Drive folder for output Doc)
        Returns: {"url": "<gdrive doc url>", "elapsed_seconds": N, "candidate": "..."}
        Errors: {"error": "<reason>"} with HTTP 4xx/5xx

    POST /download
        Source — one of (a) /tg/, (b) /drive/ as above. Just downloads to
        ~/.openclaw/media/inbound/, returns {"path": "...", "name": "...", ...}.
        Useful when you want to download then transcribe in two steps, or
        download multiple TG messages.

    GET /healthz
        Returns: {"ok": true}

Default folder_id = YOUR_DRIVE_FOLDER_ID (iDev Записи собесов).
"""
import subprocess, json, time, sys, os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SCRIPTS_DIR = Path(__file__).parent
ORCHESTRATOR = str(SCRIPTS_DIR / "orchestrator.py")
TG_DOWNLOAD = str(SCRIPTS_DIR / "tg_download.py")
DRIVE_DOWNLOAD = str(SCRIPTS_DIR / "drive_download.py")
DEFAULT_FOLDER_ID = "YOUR_DRIVE_FOLDER_ID"
TIMEOUT = 1800  # 30 min cap per request


def resolve_audio_path(data):
    """Returns (path, error). One of (path, None) or (None, error_dict)."""
    if data.get("audio_path"):
        p = Path(data["audio_path"]).expanduser()
        if not p.exists():
            return None, {"error": f"audio not found: {p}"}
        return str(p), None

    if data.get("tg"):
        tg = data["tg"]
        chat = tg.get("chat")
        if not chat:
            return None, {"error": "tg.chat required"}
        # Use uv to ensure consistent Telethon version (system Python 3.9 has incompatible session format)
        cmd = [os.path.expanduser("~/.transcribe/venv/bin/python"), TG_DOWNLOAD, str(chat)]
        if tg.get("message_id"):
            cmd += ["--message-id", str(tg["message_id"])]
        else:
            cmd += ["--limit", "1"]
        sys.stderr.write(f"  → {' '.join(cmd)}\n"); sys.stderr.flush()
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        try:
            out = json.loads(proc.stdout.strip().split("\n")[-1])
        except Exception:
            return None, {"error": "tg_download returned non-JSON", "stdout": proc.stdout[-500:], "stderr": proc.stderr[-500:]}
        if "error" in out:
            return None, {"error": f"tg_download: {out['error']}"}
        files = out.get("files", [])
        if not files:
            return None, {"error": "no audio/video files found in TG chat"}
        return files[0]["path"], None

    if data.get("drive"):
        drv = data["drive"]
        ref = drv.get("file_id_or_url") or drv.get("file_id")
        if not ref:
            return None, {"error": "drive.file_id_or_url required"}
        cmd = [os.path.expanduser("~/.transcribe/venv/bin/python"), DRIVE_DOWNLOAD, ref]
        sys.stderr.write(f"  → {' '.join(cmd)}\n"); sys.stderr.flush()
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        try:
            out = json.loads(proc.stdout.strip().split("\n")[-1])
        except Exception:
            return None, {"error": "drive_download returned non-JSON", "stdout": proc.stdout[-500:], "stderr": proc.stderr[-500:]}
        if "error" in out:
            return None, {"error": f"drive_download: {out['error']}"}
        return out["path"], None

    return None, {"error": "provide one of: audio_path | tg | drive"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {fmt%args}\n"); sys.stderr.flush()

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length).decode("utf-8")
        return json.loads(body)

    def do_GET(self):
        if self.path == "/healthz":
            self._send(200, {"ok": True})
            return
        if self.path.startswith("/recent"):
            limit = 5
            if "limit=" in self.path:
                try:
                    limit = int(self.path.split("limit=")[1].split("&")[0])
                except Exception:
                    pass
            recent_log = Path(os.path.expanduser("~/.transcribe/recent.jsonl"))
            entries = []
            if recent_log.exists():
                lines = recent_log.read_text().splitlines()
                for line in lines[-50:]:
                    if line.strip():
                        try:
                            entries.append(json.loads(line))
                        except Exception:
                            pass
            entries = entries[-limit:][::-1]  # newest first
            self._send(200, {"recent": entries, "count": len(entries)})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):
        try:
            data = self._read_json()
        except Exception as e:
            self._send(400, {"error": f"bad request body: {e}"})
            return

        if self.path == "/download":
            path, err = resolve_audio_path(data)
            if err:
                self._send(400, err)
                return
            self._send(200, {"path": path})
            return

        if self.path != "/transcribe":
            self._send(404, {"error": "not found"})
            return

        path, err = resolve_audio_path(data)
        if err:
            self._send(400, err)
            return

        candidate = data.get("candidate_name", "Кандидат")
        folder_id = data.get("folder_id", DEFAULT_FOLDER_ID)

        t0 = time.time()
        sys.stderr.write(f"  → orchestrator.py {path!r} {candidate!r} {folder_id!r}\n"); sys.stderr.flush()
        try:
            proc = subprocess.run(
                ["python3", ORCHESTRATOR, path, candidate, folder_id],
                capture_output=True, text=True, timeout=TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            self._send(504, {"error": f"orchestrator timed out after {TIMEOUT}s"})
            return
        elapsed = time.time() - t0

        if proc.returncode != 0:
            self._send(500, {
                "error": "orchestrator failed",
                "exit": proc.returncode,
                "stderr": proc.stderr[-2000:],
            })
            return

        url_lines = [l.strip() for l in proc.stdout.split("\n") if l.strip()]
        if not url_lines or not url_lines[-1].startswith("http"):
            self._send(500, {"error": "no URL in orchestrator output", "stdout_tail": proc.stdout[-1000:]})
            return

        self._send(200, {
            "url": url_lines[-1],
            "elapsed_seconds": round(elapsed, 1),
            "candidate": candidate,
            "audio_path": path,
        })


if __name__ == "__main__":
    addr = ("127.0.0.1", 9999)
    sys.stderr.write(f"transcribe server listening on http://{addr[0]}:{addr[1]}\n")
    sys.stderr.write(f"orchestrator: {ORCHESTRATOR}\n")
    sys.stderr.flush()
    HTTPServer(addr, Handler).serve_forever()
