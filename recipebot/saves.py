"""Saved recipe lists for the family website, kept on the NAS instead of only in one browser.

The page used to keep "My list" in the browser's localStorage, which is per browser and per address, so
the list "went missing" on another phone, another browser, another address of the same site, or when
the browser cleared its storage. Now every list is one JSON file in DATA_DIR, named by a random key
that the page makes and carries in its address (?list=<key>). Whoever has the link has the list; there
is no login and no way to list keys.

nginx (site-nginx.conf) passes /api/list/ here. The Funnel makes this reachable from the internet, so
everything a client sends is checked and capped. Standard library only: the recipe-saves container is
a stock Python image with no .env, no secrets and write access to DATA_DIR alone.

    POST /api/list/<key>   body {"add": [recipe, ...], "remove": [url, ...]}   ->   {"saved": [recipe, ...]}

Changes are sent as add and remove, not as a whole list, so two devices on one list do not overwrite
each other. An empty body reads the list. A key that has no list reads as empty and creates no file.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PATH = re.compile(r"/api/list/([A-Za-z0-9_-]{22,64})")   # 22 base64url characters = 128 random bits
MAX_BODY = 1_000_000      # bytes in one request (the first sync of an old browser list is the big one)
MAX_ITEMS = 300           # recipes in one list
MAX_ITEM = 32_000         # bytes of one recipe as JSON
MAX_URL = 2_000
MAX_LISTS = 300           # ponytail: a hard cap on files, no expiry; add a "not opened for a year" sweep if it fills

_lock = threading.Lock()  # ponytail: one lock for all lists; a family site makes a few writes a day


class Rejected(ValueError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _url(value) -> str:
    if not (isinstance(value, str) and value.startswith("https://") and len(value) <= MAX_URL):
        raise Rejected(400, "each url must be an https link")
    return value


def clean(ops) -> tuple[list[dict], set[str]]:
    """Check a request body. A saved recipe is the object the page shows (title, ingredients, steps ...),
    kept whole because a dish leaves the daily feed after 90 days and a pasted link was never in it. So
    the check is on shape and size, not on a catalogue of known recipes."""
    if not isinstance(ops, dict) or set(ops) - {"add", "remove"}:
        raise Rejected(400, "body must be {add, remove}")
    add, remove = ops.get("add", []), ops.get("remove", [])
    if not isinstance(add, list) or not isinstance(remove, list) or len(add) > MAX_ITEMS or len(remove) > MAX_ITEMS:
        raise Rejected(400, "add and remove must be short lists")
    for item in add:
        if not isinstance(item, dict):
            raise Rejected(400, "each recipe must be an object")
        _url(item.get("url"))
        if len(json.dumps(item, ensure_ascii=False).encode()) > MAX_ITEM:
            raise Rejected(413, "one recipe is too large")
    return add, {_url(u) for u in remove}


def apply(saved: list[dict], add: list[dict], remove: set[str]) -> list[dict]:
    """Remove first, then put the new ones on top (newest first). A recipe already in the list stays as it is."""
    out = [r for r in saved if r["url"] not in remove]
    have = {r["url"] for r in out}
    fresh = []
    for item in add:
        if item["url"] not in have:
            have.add(item["url"])
            fresh.append(item)
    return fresh + out


def update(data_dir: Path, key: str, ops) -> list[dict]:
    """Apply one request to the list file of this key and return the list. The file is replaced in one
    step (tmp + rename), so a crash or a full disk leaves the old list, never half a list."""
    add, remove = clean(ops)
    path = data_dir / f"{key}.json"
    with _lock:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            saved = []
        new = apply(saved, add, remove)
        if new == saved:
            return saved
        if len(new) > MAX_ITEMS:
            raise Rejected(413, f"a list holds at most {MAX_ITEMS} recipes")
        if not saved and not path.exists() and sum(1 for _ in data_dir.glob("*.json")) >= MAX_LISTS:
            raise Rejected(507, "no room for another list")
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(new, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return new


class Handler(BaseHTTPRequestHandler):
    data_dir = Path(os.environ.get("DATA_DIR", "/data"))
    timeout = 15              # a stalled client cannot hold a thread

    def _send(self, status: int, body: dict) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        m = PATH.fullmatch(self.path)
        if not m:
            return self._send(404, {"error": "not found"})
        key, note = m.group(1), ""
        try:
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise Rejected(400, "bad Content-Length")
            if not 0 <= size <= MAX_BODY:
                raise Rejected(413, "request too large")
            try:
                ops = json.loads(self.rfile.read(size) or b"{}")
            except (ValueError, RecursionError):
                raise Rejected(400, "body is not JSON")
            saved = update(self.data_dir, key, ops)
            status, body = 200, {"saved": saved}
            note = f"+{len(ops.get('add', []))} -{len(ops.get('remove', []))} -> {len(saved)} saved"
        except Rejected as exc:
            status, body, note = exc.status, {"error": str(exc)}, str(exc)
        except Exception as exc:       # disk full, unreadable file: say so, keep serving the other lists
            status, body, note = 500, {"error": "server error"}, repr(exc)
        # the key is the only secret: the log shows its first 6 characters
        print(f"list {key[:6]}… {status} {note}", file=sys.stderr, flush=True)
        self._send(status, body)

    def log_message(self, *args) -> None:      # the default line prints the whole path, which holds the key
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
