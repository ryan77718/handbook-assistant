"""A small local web server for the chat page. Listens on this PC only."""

from __future__ import annotations

import json
import threading
import urllib.parse
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import answer
from .download import HANDBOOK_DIR, ROOT

HOST = "127.0.0.1"
PORT = 8770
WEB_DIR = Path(__file__).resolve().parent / "web"
RESULTS_DIR = ROOT / "results"
MAX_QUESTION = 500

_model_lock = threading.Lock()   # the laptop can only run one model answer at a time
SETUP = answer.get_setup()       # which answering setup the chat page uses (see answer.SETUPS)

PAGES = {"/": "index.html", "/index.html": "index.html", "/scorecard": "scorecard.html",
         "/scorecard.html": "scorecard.html"}
STATIC_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".svg": "image/svg+xml", ".woff2": "font/woff2"}


def model_ready() -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=3) as resp:
            names = {m.get("name") for m in json.load(resp).get("models", [])}
        return answer.MODEL in names
    except (OSError, ValueError):
        return False


def handbook_manifest() -> dict:
    try:
        return json.loads((HANDBOOK_DIR / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def latest_scorecard() -> dict | None:
    path = RESULTS_DIR / "latest.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def list_runs() -> list[dict]:
    path = RESULTS_DIR / "runs.json"
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def scorecard_for(run_id: str) -> dict | None:
    known = {r["run_id"] for r in list_runs()}
    if run_id not in known:          # only runs the index knows about, never an arbitrary path
        return None
    path = RESULTS_DIR / run_id / "scorecard.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def passage_json(rank: int, p) -> dict:
    return {"rank": rank, "id": p.id, "page_title": p.page_title, "section": p.section,
            "url": p.url, "text": p.text}


class Handler(BaseHTTPRequestHandler):
    server_version = "HandbookAssistant/0.1"

    def log_message(self, fmt, *args):  # keep the console quiet
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data) -> None:
        self._send(status, json.dumps(data).encode(), "application/json; charset=utf-8")

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in PAGES:
            page = WEB_DIR / PAGES[path]
            if page.is_file():
                self._send(HTTPStatus.OK, page.read_bytes(), "text/html; charset=utf-8")
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not built yet"})
        elif path.startswith("/static/"):
            name = path[len("/static/"):]
            target = (WEB_DIR / name).resolve()
            if WEB_DIR.resolve() in target.parents and target.suffix in STATIC_TYPES and target.is_file():
                self._send(HTTPStatus.OK, target.read_bytes(), STATIC_TYPES[target.suffix])
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        elif path == "/api/status":
            manifest = handbook_manifest()
            self._json(HTTPStatus.OK, {
                "model": answer.MODEL,
                "model_ready": model_ready(),
                "handbook_commit": manifest.get("commit", ""),
                "handbook_date": manifest.get("commit_date", ""),
                "pages": manifest.get("file_count", 0),
                "sections": len(manifest.get("sections", [])),
                "top_k": SETUP.top_k,
                "setup": SETUP.name,
                "setup_description": SETUP.description,
                "search": "keyword search" + (" + search words from the model" if SETUP.rewrite else "")
                          + (" + meaning search" if SETUP.meaning else ""),
                "passages": len(answer.index().passages),
            })
        elif path == "/api/search":
            query = urllib.parse.parse_qs(self.path.partition("?")[2]).get("q", [""])[0].strip()
            if not query or len(query) > MAX_QUESTION:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Send a question in ?q="})
                return
            # a quick keyword-only preview shown while the model works; /api/ask returns the final list
            hits = answer.index().search(query, SETUP.top_k)
            self._json(HTTPStatus.OK, [passage_json(n, h.passage) for n, h in enumerate(hits, start=1)])
        elif path == "/api/scorecard":
            run_id = urllib.parse.parse_qs(self.path.partition("?")[2]).get("run", [""])[0]
            card = scorecard_for(run_id) if run_id else latest_scorecard()
            self._json(HTTPStatus.OK if card else HTTPStatus.NOT_FOUND, card or {"error": "no scorecard yet"})
        elif path == "/api/runs":
            self._json(HTTPStatus.OK, list_runs())
        elif path.startswith("/results/") and path.endswith("/misses.csv"):
            run_id = urllib.parse.unquote(path[len("/results/"):-len("/misses.csv")])
            target = RESULTS_DIR / run_id / "misses.csv"
            if run_id in {r["run_id"] for r in list_runs()} and target.is_file():
                self.send_response(HTTPStatus.OK)
                body = target.read_bytes()
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="misses-{run_id}.csv"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self):
        if self.path != "/api/ask":
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(min(length, 10_000)) or b"{}")
            question = str(payload.get("question", "")).strip()
        except (ValueError, TypeError):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "Send JSON like {\"question\": \"...\"}"})
            return
        if not question:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "Type a question first."})
            return
        if len(question) > MAX_QUESTION:
            self._json(HTTPStatus.BAD_REQUEST, {"error": f"Keep questions under {MAX_QUESTION} characters."})
            return
        with _model_lock:
            result = answer.ask(question, SETUP)
        data = result.to_dict()
        by_id = {p.id: p for p in answer.index().passages}
        data["passages"] = [passage_json(n, by_id[pid]) for n, pid in enumerate(result.retrieved, start=1) if pid in by_id]
        self._json(HTTPStatus.OK, data)


def serve(host: str = HOST, port: int = PORT, setup: str | None = None) -> None:
    global SETUP
    SETUP = answer.get_setup(setup)
    answer.index()  # build the search index before the first question
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"Handbook Assistant is running at http://{host}:{port} with setup {SETUP.name}  (close this window to stop it)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
