#!/usr/bin/env python3
"""roseDIARY (cc.dry) local HTTP server."""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import sys
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict

SYS_DIR = Path(__file__).resolve().parent
STATIC_DIR = SYS_DIR / "static"
sys.path.insert(0, str(SYS_DIR.parent))

from dry_sys.store import (  # noqa: E402
    COVER_PRESETS,
    ClaspLockedError,
    DiaryError,
    DiaryStore,
    NotFoundError,
    OwnerAskedError,
    PromptExistsError,
    RevisionConflictError,
    today_str,
)


def _json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


_LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")


def _authority(value: str, origin: bool, port: int):
    import re as _re
    if not value or value != value.strip():
        return None
    m = _re.fullmatch(r"(?:http://)?(\[[0-9a-fA-F:.]+\]|[A-Za-z0-9.-]+)(?::([0-9]{1,5}))?", value)
    if not m:
        return None
    if origin and not value.lower().startswith("http://"):
        return None
    if not origin and "://" in value:
        return None
    host = m.group(1).lower()
    if host not in _LOOPBACK_NAMES:
        return None
    p = int(m.group(2)) if m.group(2) is not None else 80
    if p != int(port):
        return None
    return host, p


def local_request_ok(headers, port: int) -> bool:
    """Same check the Rosewood host uses for its Drive API (f0d0c0f): the Host must be this
    server's loopback address and port, and any Origin must match it. A local program can
    still send these headers itself; this only stops other web pages and DNS-rebinding hosts."""
    hosts = headers.get_all("Host") or []
    if len(hosts) != 1:
        return False
    host = _authority(hosts[0], False, port)
    if host is None:
        return False
    origins = headers.get_all("Origin") or []
    if origins:
        if len(origins) != 1:
            return False
        o = _authority(origins[0], True, port)
        if o is None or o != host:
            return False
    site = str(headers.get("Sec-Fetch-Site") or "").lower()
    if site in ("cross-site", "same-site"):
        return False
    return True


class DiaryHandler(BaseHTTPRequestHandler):
    store: DiaryStore

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Quiet logging; only print errors
        pass

    def _send_json(self, obj: Any, status: int = 200) -> None:
        raw = _json_bytes(obj)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, path: Path, content_type: str | None = None) -> None:
        if not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        raw = path.read_bytes()
        ctype = content_type or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(min(length, 25 * 1024 * 1024))
        return json.loads(raw.decode("utf-8"))

    def _handle_error(self, err: Exception) -> None:
        if isinstance(err, ClaspLockedError):
            self._send_json({"ok": False, "error": str(err), "clasped": True}, status=423)
        elif isinstance(err, PromptExistsError):
            self._send_json({"ok": False, "error": str(err)}, status=409)
        elif isinstance(err, OwnerAskedError):
            self._send_json({"ok": False, "error": str(err)}, status=403)
        elif isinstance(err, RevisionConflictError):
            self._send_json({"ok": False, "error": str(err), **getattr(err, "detail", {})}, status=409)
        elif isinstance(err, NotFoundError):
            self._send_json({"ok": False, "error": str(err)}, status=404)
        elif isinstance(err, DiaryError):
            self._send_json({"ok": False, "error": str(err)}, status=400)
        else:
            self._send_json({"ok": False, "error": str(err)}, status=500)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path == "/api/health":
                self._send_json({"ok": True, "rom": "cc.dry", "title": "roseDIARY", "version": "0.1.2"})
                return

            if path == "/api/status":
                self._send_json({
                    "ok": True,
                    **self.store.status(),
                    "cover_presets": COVER_PRESETS,
                })
                return

            if path == "/api/volumes":
                self._send_json({"ok": True, "volumes": self.store.list_volumes()})
                return

            if path == "/api/nights":
                vol = (qs.get("volume") or [None])[0]
                month = (qs.get("month") or [None])[0]
                self._send_json({"ok": True, "nights": self.store.list_nights(volume=vol, month=month)})
                return

            if path == "/api/stamps":
                target = (qs.get("target") or ["today"])[0]
                self._send_json({"ok": True, "night": self.store.get_stamps(target)})
                return

            if path == "/api/entry/history":
                target = (qs.get("target") or ["today"])[0]
                self._send_json({"ok": True, "history": self.store.entry_history(target)})
                return

            if path == "/api/search":
                q = (qs.get("q") or [""])[0]
                hits = self.store.search_full_open(q)
                self._send_json({"ok": True, "clasped": self.store.is_clasped(), "hits": hits})
                return

            if path == "/api/night":
                target = (qs.get("target") or ["today"])[0]
                if self.store.is_clasped():
                    # Return stamps only; never send entry/prompt/photos to DOM while clasped
                    st = self.store.get_stamps(target)
                    self._send_json({"ok": True, "clasped": True, "night": st})
                else:
                    data = self.store.read_night(target)
                    self._send_json({"ok": True, "clasped": False, "night": data})
                return

            if path.startswith("/api/photo/raw/"):
                parts = path[len("/api/photo/raw/"):].split("/", 1)
                if len(parts) != 2:
                    self.send_error(HTTPStatus.BAD_REQUEST)
                    return
                target = urllib.parse.unquote(parts[0])
                fname = urllib.parse.unquote(parts[1])
                p = self.store.get_photo_path(target, fname)
                self._send_file(p)
                return

            # Static files
            if path == "/favicon.ico":
                self._send_file(STATIC_DIR / "favicon.svg", "image/svg+xml")
                return
            if path in ("/", "/index.html"):
                self._send_file(STATIC_DIR / "index.html", "text/html")
                return
            rel = path.lstrip("/")
            if ".." in rel.split("/"):
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            f = STATIC_DIR / rel
            if f.is_file():
                self._send_file(f)
                return
            self.send_error(HTTPStatus.NOT_FOUND)
        except Exception as e:
            self._handle_error(e)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if not local_request_ok(self.headers, self.server.server_address[1]):
            self._send_json({"ok": False, "error": "roseDIARY only accepts changes from its own window on this computer."}, status=403)
            return
        try:
            body = self._read_json()

            if path == "/api/clasp/open":
                if self.headers.get("X-RoseDiary-UI") != "1":
                    self._send_json({"ok": False, "error": "Only the owner in the roseDIARY window can unlatch the clasp."}, status=403)
                    return
                st = self.store.open_clasp_from_ui()
                self._send_json({"ok": True, "clasp": st["clasp"]})
                return

            if path == "/api/clasp/lock":
                changed, st = self.store.lock_clasp()
                self._send_json({"ok": True, "clasp": st["clasp"], "changed": changed})
                return

            if path == "/api/activity":
                st = self.store.touch_activity()
                self._send_json({"ok": True, "clasp": st["clasp"]})
                return

            if path == "/api/editing":
                st = self.store.set_editing(bool(body.get("editing")), body.get("night_id"))
                self._send_json({"ok": True, "editing": st["editing"]})
                return

            if path == "/api/entry/write":
                base_rev = body.get("base_rev")
                write_id = body.get("write_id")
                previous = body.get("unconfirmed_writes")
                res = self.store.write_entry(
                    write_id=write_id if isinstance(write_id, str) and 0 < len(write_id) <= 100 else None,
                    unconfirmed_writes=[x for x in previous[-20:] if isinstance(x, str)] if isinstance(previous, list) else None,
                    target=body.get("target") or "today",
                    mode=body.get("mode") or "set",
                    text=body.get("text") or "",
                    after=body.get("after"),
                    by=body.get("by") or "owner",
                    from_ui=True,
                    base_rev=int(base_rev) if isinstance(base_rev, int) and not isinstance(base_rev, bool) else None,
                    resolution=str(body.get("resolution") or ""),
                )
                self._send_json(res)
                return

            if path == "/api/prompt/set":
                res = self.store.prompt_set(
                    text=body.get("text") or "",
                    date_str=body.get("date") or today_str(),
                    source=body.get("source") or "",
                    replace=bool(body.get("replace", True)),
                    by=body.get("by") or "you",
                    from_ui=True,
                )
                self._send_json(res)
                return

            if path == "/api/prompt/undo":
                res = self.store.prompt_undo(body.get("date") or today_str())
                self._send_json(res)
                return

            if path == "/api/photo/attach":
                data_url = body.get("data_url") or ""
                if "," in data_url:
                    _, b64 = data_url.split(",", 1)
                else:
                    b64 = data_url
                raw = base64.b64decode(b64)
                res = self.store.photo_attach(
                    target=body.get("target") or "today",
                    file_bytes=raw,
                    filename=body.get("filename") or "paper-page.png",
                    by="owner",
                    transcribe=bool(body.get("transcribe", False)),
                )
                self._send_json(res)
                return

            if path == "/api/photo/remove":
                res = self.store.photo_remove(
                    target=body.get("target") or "today",
                    photo_id=body.get("photo_id") or "",
                    from_ui=True,
                )
                self._send_json(res)
                return

            if path == "/api/transcribe":
                res = self.store.transcribe_page(
                    target=body.get("target") or "today",
                    text=body.get("text"),
                    by="owner",
                    verify=bool(body.get("verify", False)),
                    from_ui=True,
                )
                self._send_json(res)
                return

            if path == "/api/volume/create":
                vol = self.store.create_volume(
                    title=body.get("title") or "",
                    era=body.get("era") or "",
                    date_from=body.get("from") or "",
                    date_to=body.get("to") or "",
                    cover=body.get("cover") or "sage-linen",
                )
                self._send_json({"ok": True, "volume": vol})
                return

            if path == "/api/volume/rename":
                vol = self.store.rename_volume(body.get("volume") or "", body.get("title") or "")
                self._send_json({"ok": True, "volume": vol})
                return

            if path == "/api/volume/trash":
                res = self.store.trash_volume(body.get("volume") or "")
                self._send_json({"ok": True, **res})
                return

            if path == "/api/volume/import-page":
                data_url = body.get("data_url") or ""
                _, b64 = data_url.split(",", 1) if "," in data_url else ("", data_url)
                raw = base64.b64decode(b64)
                res = self.store.import_volume_page(
                    vol_ref=body.get("volume") or "",
                    page_date=body.get("date") or today_str(),
                    file_bytes=raw,
                    filename=body.get("filename") or "journal-page.png",
                    transcribe=bool(body.get("transcribe", False)),
                    transcription_text=body.get("transcription_text") or "",
                )
                self._send_json(res)
                return

            if path == "/api/night/trash":
                res = self.store.trash_night(body.get("target") or "", from_ui=True)
                self._send_json(res)
                return

            self.send_error(HTTPStatus.NOT_FOUND)
        except Exception as e:
            self._handle_error(e)


def serve(port: int, store_path: str | None = None, host: str = "127.0.0.1") -> None:
    store = DiaryStore(store_path)
    store.reset_clasp_on_boot()

    class BoundHandler(DiaryHandler):
        pass

    BoundHandler.store = store
    httpd = ThreadingHTTPServer((host, port), BoundHandler)
    print(f"roseDIARY (cc.dry) listening on http://{host}:{port}/ (store: {store.root})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main() -> int:
    ap = argparse.ArgumentParser(description="roseDIARY (cc.dry) server")
    ap.add_argument("--port", type=int, default=int(os.environ.get("DRY_PORT", "43196")))
    ap.add_argument("--host", default=os.environ.get("DRY_HOST", "127.0.0.1"))
    ap.add_argument("--store", default=os.environ.get("DRY_STORE") or None)
    args = ap.parse_args()
    serve(args.port, args.store, args.host)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
