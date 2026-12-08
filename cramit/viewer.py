import json
import re
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cramit import correct, match, stt

HTML = Path(__file__).with_name("viewer.html")
AUDIO_TYPES = {
    ".m4a": "audio/mp4", ".mp4": "audio/mp4", ".aac": "audio/aac", ".mp3": "audio/mpeg",
    ".wav": "audio/wav", ".flac": "audio/flac", ".ogg": "audio/ogg", ".webm": "audio/webm",
}


def valid_sections(body, n_pages: int) -> list[dict]:
    sections = [{"page": int(s["page"]), "start": float(s["start"]), "end": float(s["end"]),
                 "last": int(s.get("last") or s["page"]), "title": str(s.get("title") or "")[:200] or None}
                for s in body]
    for s in sections:
        if not 1 <= s["page"] <= s["last"] <= n_pages or s["start"] >= s["end"]:
            raise ValueError(s)
    for a, b in zip(sections, sections[1:]):
        if a["end"] > b["start"]:
            raise ValueError(b)
    return sections


def make_handler(index_path: Path, audio: Path):
    lock = threading.Lock()

    def edit_index(change):
        with lock:
            index = json.loads(index_path.read_text())
            change(index)
            tmp = index_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(index, ensure_ascii=False, indent=1))
            tmp.replace(index_path)
            return index

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/":
                self.send_body(HTML.read_bytes(), "text/html; charset=utf-8")
            elif path == "/index.json":
                self.send_body(index_path.read_bytes(), "application/json; charset=utf-8")
            elif path == "/audio":
                self.send_audio()
            else:
                self.send_error(404)

        def do_POST(self):
            # JSON이 아니면 받지 않는다. 다른 웹사이트가 폼으로 index.json을 덮어쓰지 못하게 한다(JSON 요청은 CORS 사전 확인에서 막힌다).
            if self.headers.get("Content-Type") != "application/json":
                self.send_error(404)
                return
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            except ValueError:
                self.send_error(400)
                return
            if self.path == "/sections":
                self.save_sections(body)
            elif self.path == "/correct":
                self.correct_section(body)
            else:
                self.send_error(404)

        def save_sections(self, body):
            index = json.loads(index_path.read_text())
            try:
                sections = valid_sections(body, len(index["pages"]))
            except (ValueError, KeyError, TypeError):
                self.send_error(400)
                return
            edit_index(lambda index: index.update(sections=sections))
            self.send_json({})

        def correct_section(self, body):
            index = json.loads(index_path.read_text())
            try:
                sec = index["sections"][int(body["section"])]
            except (ValueError, KeyError, TypeError, IndexError):
                self.send_error(400)
                return
            segments = [stt.Segment(**s) for s in index["segments"]]
            pages = [p["text"] for p in index["pages"]]
            jobs = correct.plan(segments, [match.Section(**sec)], pages, index.get("corrections", {}), rest=False)
            fixed, errors = correct.run(jobs)
            if errors and not fixed:
                self.send_json({"error": errors[0]}, 502)
                return
            index = edit_index(lambda index: index.setdefault("corrections", {}).update(
                {str(i): t for i, t in fixed.items()}))
            self.send_json({"corrections": index["corrections"]})

        def send_json(self, data, status: int = 200):
            self.send_body(json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

        def send_body(self, body: bytes, ctype: str, status: int = 200):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        # 브라우저는 재생 위치를 옮길 때 Range로 일부만 달라고 한다. 이걸 안 받으면 Safari는 재생조차 안 된다.
        def send_audio(self):
            size = audio.stat().st_size
            start, end = 0, size - 1
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if m and (m[1] or m[2]):
                if m[1]:
                    start = int(m[1])
                    end = min(int(m[2]), size - 1) if m[2] else size - 1
                else:
                    start = max(size - int(m[2]), 0)
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", AUDIO_TYPES.get(audio.suffix.lower(), "application/octet-stream"))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            try:
                with audio.open("rb") as f:
                    f.seek(start)
                    remaining = end - start + 1
                    while remaining > 0:
                        chunk = f.read(min(1 << 16, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    return Handler


def serve(index_path: Path, port: int = 0, open_browser: bool = True) -> None:
    audio = Path(json.loads(index_path.read_text())["audio"])
    if not audio.is_file():
        raise FileNotFoundError(f"녹음 파일이 없습니다: {audio}")
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(index_path, audio))
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"뷰어: {url}  (끄려면 Ctrl+C)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
