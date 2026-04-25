#!/usr/bin/env python3
"""HTTP bridge for transcribe pipeline. Runs on host (not Docker) so
mlx-whisper has access to Apple Metal. Alice (openclaw in Docker) calls
this via host.docker.internal:9999.

Endpoints:
    POST /transcribe
        Body: {"audio_path": "<host abs path>",
               "candidate_name": "Кандидат" (optional),
               "folder_id": "<gdrive folder>" (optional)}
        Returns: {"url": "<gdrive url>", "elapsed": <seconds>}
        Errors: {"error": "<reason>"} with HTTP 4xx/5xx

    GET /healthz
        Returns: {"ok": true}

Default folder_id = YOUR_DRIVE_FOLDER_ID (iDev Записи собесов).

Run:
    python3 ~/.claude/skills/transcribe/scripts/server.py
or via launchd (see ~/.claude/skills/transcribe/scripts/com.kuznetsov.transcribe-server.plist).
"""
import subprocess, json, time, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ORCHESTRATOR = str(Path(__file__).parent / "orchestrator.py")
DEFAULT_FOLDER_ID = "YOUR_DRIVE_FOLDER_ID"
TIMEOUT = 1800  # 30 min cap per request

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {fmt%args}\n")
        sys.stderr.flush()

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            self._send(200, {"ok": True})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/transcribe":
            self._send(404, {"error": "not found"})
            return

        try:
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            data = json.loads(body)
        except Exception as e:
            self._send(400, {"error": f"bad request body: {e}"})
            return

        audio_path = data.get("audio_path")
        if not audio_path:
            self._send(400, {"error": "audio_path required"})
            return

        candidate = data.get("candidate_name", "Кандидат")
        folder_id = data.get("folder_id", DEFAULT_FOLDER_ID)

        if not Path(audio_path).expanduser().exists():
            self._send(400, {"error": f"audio not found: {audio_path}"})
            return

        t0 = time.time()
        sys.stderr.write(f"  → orchestrator.py {audio_path!r} {candidate!r} {folder_id!r}\n")
        sys.stderr.flush()
        try:
            proc = subprocess.run(
                ["python3", ORCHESTRATOR, audio_path, candidate, folder_id],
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
            self._send(500, {
                "error": "no URL in orchestrator output",
                "stdout_tail": proc.stdout[-1000:],
            })
            return

        url = url_lines[-1]
        self._send(200, {
            "url": url,
            "elapsed_seconds": round(elapsed, 1),
            "candidate": candidate,
        })

if __name__ == "__main__":
    addr = ("127.0.0.1", 9999)
    sys.stderr.write(f"transcribe server listening on http://{addr[0]}:{addr[1]}\n")
    sys.stderr.write(f"orchestrator: {ORCHESTRATOR}\n")
    sys.stderr.flush()
    HTTPServer(addr, Handler).serve_forever()
