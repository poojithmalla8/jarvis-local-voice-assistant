#!/usr/bin/env python3
"""LAN-only YouTube-to-TECHO5 Echo Show video bridge.

Accepts a YouTube URL or search query, fetches an H.264 <=720p MP4 via yt-dlp
into a bounded local cache, serves it with HTTP Range support over LAN, and
triggers Home Assistant's esphome.jarvis_play_video service.
"""
import hashlib
import ipaddress
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = os.environ.get("BRIDGE_HOST", "0.0.0.0")
PORT = int(os.environ.get("BRIDGE_PORT", "8787"))
LAN_BASE_URL = os.environ.get("LAN_BASE_URL", "http://192.168.1.195:8787")
HA_URL = os.environ.get("HA_URL", "http://127.0.0.1:8123")
TOKEN_FILE = os.environ.get("HA_TOKEN_FILE", "/home/tinku/pi-setup/voice-gate-token.txt")
YTDLP_BIN = os.environ.get("YTDLP_BIN", "/mnt/ssd/voice-assistant/youtube-bridge/venv/bin/yt-dlp")
CACHE_DIR = Path(os.environ.get("CACHE_DIR", "/mnt/ssd/voice-assistant/youtube-bridge/cache"))
MAX_CACHE_FILES = 3
MAX_FILE_BYTES = 200 * 1024 * 1024  # 200 MB cap per video

ALLOWED_YT_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com",
    "youtu.be", "music.youtube.com",
}

CACHE_DIR.mkdir(parents=True, exist_ok=True)
_LOCK = threading.Lock()
_LAST_STATUS = {"state": "idle", "title": "", "updated_at": 0}


def read_ha_token() -> str:
    with open(TOKEN_FILE, "r", encoding="utf-8") as f:
        for line in f:
            if line.startswith("HASS_TOKEN="):
                return line.split("=", 1)[1].strip()
    raise RuntimeError("HASS_TOKEN not found")


def call_ha_service(domain: str, service: str, payload: dict) -> int:
    token = read_ha_token()
    req = urllib.request.Request(
        f"{HA_URL}/api/services/{domain}/{service}",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status


def is_allowed_client(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_private:
        return True
    # Allow Tailscale CGNAT 100.64.0.0/10
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
        return True
    return False


def prune_cache() -> None:
    files = sorted(CACHE_DIR.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[MAX_CACHE_FILES:]:
        try:
            old.unlink()
        except OSError:
            pass


def normalize_target(url: str, query: str) -> str:
    url = (url or "").strip()
    query = (query or "").strip()
    if url:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError("Only http/https YouTube URLs are allowed")
        host = (parsed.hostname or "").lower()
        if host not in ALLOWED_YT_HOSTS:
            raise ValueError("Only youtube.com / youtu.be URLs are allowed")
        return url
    if query:
        clean = re.sub(r"[\r\n\t]+", " ", query)[:120]
        return f"ytsearch1:{clean}"
    raise ValueError("Provide a YouTube url or search query")


def fetch_and_play(target: str) -> dict:
    with _LOCK:
        prune_cache()
        key = hashlib.sha256(target.encode("utf-8")).hexdigest()[:16]
        out_path = CACHE_DIR / f"{key}.mp4"
        meta_path = CACHE_DIR / f"{key}.json"

        title = "YouTube Video"
        if out_path.exists() and meta_path.exists():
            try:
                title = json.loads(meta_path.read_text(encoding="utf-8")).get("title", title)
            except Exception:
                pass
            out_path.touch()
        else:
            # First get title & video id
            info_cmd = [
                YTDLP_BIN, "--no-playlist",
                                "--print", "%(id)s\t%(title)s",
                target,
            ]
            info_res = subprocess.run(info_cmd, capture_output=True, text=True, timeout=30)
            if info_res.returncode != 0 or not info_res.stdout.strip():
                raise RuntimeError(f"yt-dlp lookup failed: {(info_res.stderr or '').strip()[:200]}")
            first_line = info_res.stdout.strip().splitlines()[0]
            parts = first_line.split("\t", 1)
            vid_id = parts[0].strip()
            title = parts[1].strip() if len(parts) > 1 else title
            watch_url = f"https://www.youtube.com/watch?v={vid_id}"

            tmp_path = CACHE_DIR / f"{key}.tmp.mp4"
            if tmp_path.exists():
                tmp_path.unlink()
            dl_cmd = [
                YTDLP_BIN, "--no-playlist",
                                "-f", "best[ext=mp4][vcodec^=avc1][height<=720]/bestvideo[ext=mp4][vcodec^=avc1][height<=720]+bestaudio[ext=m4a]/best[ext=mp4][height<=720]", "--merge-output-format", "mp4",
                "--max-filesize", str(MAX_FILE_BYTES),
                "-o", str(tmp_path),
                watch_url,
            ]
            dl_res = subprocess.run(dl_cmd, capture_output=True, text=True, timeout=90)
            if dl_res.returncode != 0 or not tmp_path.exists():
                raise RuntimeError(f"yt-dlp download failed: {(dl_res.stderr or '').strip()[:200]}")
            tmp_path.rename(out_path)
            meta_path.write_text(json.dumps({"title": title, "id": vid_id}), encoding="utf-8")
            prune_cache()

        stream_url = f"{LAN_BASE_URL}/media/{key}.mp4"
        call_ha_service("esphome", "jarvis_play_video", {"url": stream_url, "title": title[:80]})
        _LAST_STATUS.update({"state": "playing", "title": title, "updated_at": int(time.time())})
        return {"ok": True, "title": title, "stream_url": stream_url}


WATCH_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Echo Show YouTube Caster</title>
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, sans-serif; background:#0f172a; color:#f1f5f9; margin:0; padding:24px; }
  .card { max-width:520px; margin:0 auto; background:#1e293b; border-radius:16px; padding:22px; box-shadow:0 10px 30px rgba(0,0,0,.35); }
  h1 { font-size:20px; margin:0 0 8px; }
  p { color:#94a3b8; font-size:14px; margin:0 0 16px; }
  input { width:100%; box-sizing:border-box; padding:12px 14px; border-radius:10px; border:1px solid #334155; background:#0f172a; color:#fff; font-size:15px; }
  .row { display:flex; gap:10px; margin-top:12px; flex-wrap:wrap; }
  button { flex:1; padding:12px 14px; border:none; border-radius:10px; font-weight:600; font-size:14px; cursor:pointer; }
  .primary { background:#38bdf8; color:#082f49; }
  .sec { background:#334155; color:#f1f5f9; }
  .danger { background:#ef4444; color:#fff; }
  #status { margin-top:14px; font-size:14px; color:#cbd5e1; min-height:20px; }
</style>
</head>
<body>
<div class="card">
  <h1>Echo Show YouTube Caster</h1>
  <p>Paste a YouTube link or type a search query to play on Jarvis (Echo Show 5) over local Wi-Fi.</p>
  <input id="inp" placeholder="https://youtu.be/... or search query" autocomplete="off">
  <div class="row">
    <button class="primary" onclick="play()">Play on Echo Show</button>
  </div>
  <div class="row">
    <button class="sec" onclick="ctrl('pause')">Pause</button>
    <button class="sec" onclick="ctrl('resume')">Resume</button>
    <button class="danger" onclick="ctrl('stop')">Stop</button>
  </div>
  <div id="status"></div>
</div>
<script>
async function play() {
  const v = document.getElementById('inp').value.trim();
  const s = document.getElementById('status');
  if (!v) { s.textContent = 'Enter a YouTube URL or search query.'; return; }
  s.textContent = 'Loading video for Echo Show...';
  const body = /^https?:\/\//i.test(v) ? {url: v} : {query: v};
  try {
    const r = await fetch('/play', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
    const d = await r.json();
    s.textContent = r.ok ? ('Playing: ' + d.title) : ('Error: ' + (d.error || r.status));
  } catch (e) { s.textContent = 'Error: ' + e; }
}
async function ctrl(action) {
  const s = document.getElementById('status');
  const r = await fetch('/control', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({action})});
  const d = await r.json();
  s.textContent = r.ok ? ('Done: ' + action) : ('Error: ' + (d.error || r.status));
}
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _check_lan(self) -> bool:
        if not is_allowed_client(self.client_address[0]):
            self.send_error(403, "LAN only")
            return False
        return True

    def _send_json(self, code: int, obj: dict) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self._check_lan():
            return
        if self.path == "/health":
            self._send_json(200, {"ok": True, "last": _LAST_STATUS})
            return
        if self.path.split("?")[0].rstrip("/") in ("", "/watch", "/play"):
            raw = WATCH_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        m = re.fullmatch(r"/media/([0-9a-f]{16})\.mp4", self.path)
        if m:
            fpath = CACHE_DIR / f"{m.group(1)}.mp4"
            if not fpath.exists():
                self.send_error(404, "Not found")
                return
            size = fpath.stat().st_size
            rng = self.headers.get("Range")
            start, end = 0, size - 1
            status = 200
            if rng and rng.startswith("bytes="):
                spec = rng[6:].split(",")[0].strip()
                s_part, e_part = spec.split("-", 1)
                if s_part:
                    start = int(s_part)
                if e_part:
                    end = min(int(e_part), size - 1)
                if start >= size or start > end:
                    self.send_error(416, "Range Not Satisfiable")
                    return
                status = 206
            length = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            with open(fpath, "rb") as f:
                f.seek(start)
                rem = length
                while rem > 0:
                    chunk = f.read(min(65536, rem))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except BrokenPipeError:
                        break
                    rem -= len(chunk)
            return
        self.send_error(404, "Not found")

    def do_POST(self):
        if not self._check_lan():
            return
        length = min(int(self.headers.get("Content-Length", "0") or 0), 8192)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": "Invalid JSON"})
            return

        if self.path == "/play":
            try:
                target = normalize_target(body.get("url", ""), body.get("query", ""))
                if body.get("async"):
                    threading.Thread(target=lambda: fetch_and_play(target), daemon=True).start()
                    self._send_json(202, {"ok": True, "queued": True})
                else:
                    res = fetch_and_play(target)
                    self._send_json(200, res)
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if self.path == "/control":
            act = body.get("action", "")
            svc_map = {
                "pause": "jarvis_pause_video",
                "resume": "jarvis_resume_video",
                "stop": "jarvis_stop_video",
            }
            if act not in svc_map:
                self._send_json(400, {"error": "Invalid action"})
                return
            try:
                call_ha_service("esphome", svc_map[act], {})
                self._send_json(200, {"ok": True, "action": act})
            except Exception as e:
                self._send_json(500, {"error": str(e)})
            return

        self.send_error(404, "Not found")


if __name__ == "__main__":
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    httpd.serve_forever()
