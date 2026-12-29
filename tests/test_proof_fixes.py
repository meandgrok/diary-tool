"""Regression tests for Proof's roseDIARY v0.1.0 findings (scratch stores only)."""
from __future__ import annotations

import json
import re
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "prod"))

from dry_sys.server import DiaryHandler  # noqa: E402
from dry_sys.store import DiaryStore, RevisionConflictError  # noqa: E402
from test_diary import run_dry  # noqa: E402


def _server(store):
    class H(DiaryHandler):
        pass
    H.store = store
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def _post(port, path, body=None, headers=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body or {}).encode(),
        method="POST",
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def test_plain_dates_resolve(tmp_path):
    store = DiaryStore(tmp_path)
    store.open_clasp_from_ui()
    store.write_entry("today", "set", "plain date entry", from_ui=True)
    from dry_sys.store import today_str
    d = today_str()
    assert run_dry(tmp_path, "stamps", d).returncode == 0
    r = run_dry(tmp_path, "read", d)
    assert r.returncode == 0
    assert "plain date entry" in r.stdout


def test_read_prints_transcriptions_only_when_open(tmp_path):
    store = DiaryStore(tmp_path)
    store.open_clasp_from_ui()
    store.photo_attach("today", file_bytes=b"\x89PNG\r\n\x1a\nfake", filename="page.png")
    store.transcribe_page("today", text="Invented typed transcription", from_ui=True)
    r = run_dry(tmp_path, "read", "today")
    assert "Invented typed transcription" in r.stdout
    store.lock_clasp()
    r = run_dry(tmp_path, "read", "today")
    assert r.returncode == 3
    assert "Invented typed transcription" not in (r.stdout + r.stderr)


def test_stale_save_does_not_overwrite_and_keeps_both(tmp_path):
    store = DiaryStore(tmp_path)
    store.open_clasp_from_ui()
    first = store.write_entry("today", "set", "window A text", from_ui=True, base_rev=0)
    assert first["entry_rev"] == 1
    with pytest.raises(RevisionConflictError) as exc:
        store.write_entry("today", "set", "window B text", from_ui=True, base_rev=0)
    assert exc.value.detail["entry"] == "window A text"
    night = store.read_night("today")
    assert night["entry"] == "window A text"
    hist = store.entry_history("today")
    assert any(h["text"] == "window B text" and h["kind"] == "conflict" for h in hist)
    # resolving keeps the replaced disk text in history too
    store.write_entry("today", "set", "window B text", from_ui=True, base_rev=night["entry_rev"], resolution="conflict-mine")
    hist = store.entry_history("today")
    assert any(h["text"] == "window A text" for h in hist)
    assert store.read_night("today")["entry"] == "window B text"


def test_prompt_replace_does_not_bump_view_seq(tmp_path):
    store = DiaryStore(tmp_path)
    store.prompt_set("first", by="grok")
    before = store.status()["view_seq"]
    store.prompt_set("second", by="grok", replace=True)
    st = store.status()
    assert st["view_seq"] == before
    assert st["toast_seq"] >= 1
    assert st["last_toast"]["action"] == "prompt_undo"


def test_stamps_and_crate_use_cabinet_formats(tmp_path):
    import yaml
    store = DiaryStore(tmp_path)
    ndir = store.ensure_night(store.status()["tonight"])
    rd = yaml.safe_load((ndir / "rosedoc.yaml").read_text())
    assert re.fullmatch(r"crate\.[0-9A-F]{16}", rd["crate"])
    meta = yaml.safe_load((ndir / "meta.yaml").read_text())
    fields = meta["io"]["fields"]
    assert isinstance(fields, list)
    labels = {f["label"]: f["value"] for f in fields}
    assert labels["diary.date"] == store.status()["tonight"]
    assert "harbor" not in json.dumps(meta)


def test_migrates_old_stamp_mapping_and_crate(tmp_path):
    import yaml
    store = DiaryStore(tmp_path)
    ndir = store.ensure_night(store.status()["tonight"])
    (ndir / "meta.yaml").write_text("io:\n  fields:\n    diary.date: '2026-12-28'\n    diary.moon: Waning Gibbous\n")
    (ndir / "rosedoc.yaml").write_text("title: x\ncrate: dry-2026-12-28-cf571c64\nkind: diary\n")
    DiaryStore(tmp_path)
    meta = yaml.safe_load((ndir / "meta.yaml").read_text())
    assert isinstance(meta["io"]["fields"], list)
    rd = yaml.safe_load((ndir / "rosedoc.yaml").read_text())
    assert re.fullmatch(r"crate\.[0-9A-F]{16}", rd["crate"])


def test_write_routes_reject_foreign_origin_and_host(tmp_path):
    store = DiaryStore(tmp_path)
    store.reset_clasp_on_boot()
    srv, port = _server(store)
    try:
        code, _ = _post(port, "/api/clasp/open", headers={"X-RoseDiary-UI": "1", "Origin": "http://evil.example"})
        assert code == 403
        assert store.is_clasped()
        code, _ = _post(port, "/api/clasp/open", headers={"X-RoseDiary-UI": "1", "Host": "evil.example"})
        assert code == 403
        code, _ = _post(port, "/api/clasp/open", headers={"X-RoseDiary-UI": "1"})
        assert code == 200
        for path in ("/api/entry/write", "/api/prompt/set", "/api/clasp/lock", "/api/activity", "/api/editing"):
            code, _ = _post(port, path, {"text": "x"}, headers={"Origin": "https://evil.example"})
            assert code == 403, path
        code, _ = _post(port, "/api/activity", headers={"Origin": f"http://127.0.0.1:{port}"})
        assert code == 200
    finally:
        srv.shutdown()


def test_conflict_http_409(tmp_path):
    store = DiaryStore(tmp_path)
    store.open_clasp_from_ui()
    srv, port = _server(store)
    try:
        code, res = _post(port, "/api/entry/write", {"target": "today", "mode": "set", "text": "A", "base_rev": 0})
        assert code == 200 and res["entry_rev"] == 1
        code, res = _post(port, "/api/entry/write", {"target": "today", "mode": "set", "text": "B", "base_rev": 0})
        assert code == 409 and res["conflict"] is True and res["entry"] == "A"
    finally:
        srv.shutdown()


def test_frontend_save_and_privacy_hooks():
    js = (ROOT / "prod/dry_sys/static/app.js").read_text()
    assert "SAVE_MAX_WAIT_MS" in js
    assert "pagehide" in js and "visibilitychange" in js
    assert "base_rev" in js
    assert "localStorage.setItem(\"dry.skin\"" in js
    assert "localStorage.setItem" in js and js.count("localStorage.setItem") == 1
    assert "sessionStorage" not in js
    html = (ROOT / "prod/dry_sys/static/index.html").read_text()
    assert "fonts.googleapis.com" not in html
    assert "favicon" in html
