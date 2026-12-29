"""Comprehensive tests for roseDIARY (cc.dry): moon, store privacy, all dry.py verbs, and HTTP API."""
from __future__ import annotations

import base64
import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "prod"))

from dry_sys.moon import moon_for_date
from dry_sys.server import DiaryHandler
from dry_sys.store import DiaryStore
from http.server import ThreadingHTTPServer

DRY = [sys.executable, str(ROOT / "dry.py")]

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def run_dry(store_dir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        DRY + ["--store", str(store_dir)] + list(args),
        capture_output=True,
        text=True,
    )


def test_moon_dec_28_2026():
    m = moon_for_date("2026-12-28")
    assert m["name"] == "Waning Gibbous"
    assert m["illum"] == 75
    assert m["illum_label"] == "75%"


def test_seed_empty_winter_2026_no_placeholder(tmp_path: Path):
    store = DiaryStore(tmp_path)
    vols = store.list_volumes()
    assert len(vols) == 1
    assert vols[0]["title"] == "Winter 2026"
    assert vols[0]["live"] is True
    # Ensure no placeholder entry text anywhere
    store.open_clasp_from_ui()
    night = store.read_night("today")
    assert night["entry"] == ""
    assert night["prompt"] is None


def test_no_unlock_verb_in_help(tmp_path: Path):
    res = run_dry(tmp_path, "--help")
    assert res.returncode == 0
    usage_block = res.stdout.split("\n\n")[0].lower()
    assert "unlock" not in usage_block
    bad = run_dry(tmp_path, "unlock")
    assert bad.returncode != 0


def test_all_cli_verbs_and_clasp_privacy(tmp_path: Path):
    # 1. status & volumes while clasped
    r = run_dry(tmp_path, "status", "--json")
    assert r.returncode == 0
    st = json.loads(r.stdout)
    assert st["clasp"] == "clasped"

    r = run_dry(tmp_path, "volumes", "--json")
    assert r.returncode == 0
    assert len(json.loads(r.stdout)["volumes"]) == 1

    r = run_dry(tmp_path, "nights", "--json")
    assert r.returncode == 0
    nights = json.loads(r.stdout)["nights"]
    assert len(nights) >= 1

    # 2. prompt set WORKS while clasped!
    r = run_dry(tmp_path, "prompt", "set", "--text", "What stayed gentle today?", "--source", "day notes", "--by", "grok", "--no-focus", "--json")
    assert r.returncode == 0
    pr = json.loads(r.stdout)
    assert pr["rev"] == 1
    assert pr["by"] == "grok"

    # 3. prompt status NEVER returns prompt text
    r = run_dry(tmp_path, "prompt", "status", "--json")
    assert r.returncode == 0
    ps = json.loads(r.stdout)
    assert ps["exists"] is True
    assert "What stayed gentle" not in r.stdout

    # 4. duplicate identical prompt -> already_there
    r = run_dry(tmp_path, "prompt", "set", "--text", "What stayed gentle today?", "--by", "grok", "--json")
    assert r.returncode == 0
    assert json.loads(r.stdout)["status"] == "already_there"

    # 5. different prompt without --replace -> exit 2 refusal
    r = run_dry(tmp_path, "prompt", "set", "--text", "Second prompt", "--by", "grok")
    assert r.returncode == 2
    assert "--replace" in r.stderr

    # 6. with --replace -> rev 2, and prompt undo restores rev 1
    r = run_dry(tmp_path, "prompt", "set", "--text", "Second prompt", "--replace", "--by", "grok", "--json")
    assert r.returncode == 0
    assert json.loads(r.stdout)["rev"] == 2

    r = run_dry(tmp_path, "prompt", "undo", "--json")
    assert r.returncode == 0
    assert json.loads(r.stdout)["restored_rev"] == 1

    # 7. Clasp refusals: read, write, photo attach, transcribe MUST fail with exit 3
    for cmd in [
        ["read", "today"],
        ["write", "today", "--append", "Secret note"],
        ["transcribe", "today"],
    ]:
        rr = run_dry(tmp_path, *cmd)
        assert rr.returncode == 3, f"Expected exit 3 for {cmd}, got {rr.returncode}: {rr.stderr}"
        assert "clasped" in rr.stderr.lower()

    img_file = tmp_path / "sample.png"
    img_file.write_bytes(TINY_PNG)
    rr = run_dry(tmp_path, "photo", "attach", "today", "--file", str(img_file))
    assert rr.returncode == 3

    # 8. View commands work while clasped (stay clasped)
    for vc in [["view", "today"], ["view", "shelf"], ["view", "volume", "Winter 2026"]]:
        rv = run_dry(tmp_path, *vc, "--json")
        assert rv.returncode == 0
        assert json.loads(rv.stdout)["clasp"] == "clasped"

    # 9. Stamps & search-stamps work while clasped and NEVER leak prompt/entry text
    rst = run_dry(tmp_path, "stamps", "today", "--json")
    assert rst.returncode == 0
    stamps_obj = json.loads(rst.stdout)
    assert "diary.word_count" not in stamps_obj["stamps"]
    assert "What stayed gentle" not in rst.stdout

    rsearch_miss = run_dry(tmp_path, "search-stamps", "gentle", "--json")
    assert rsearch_miss.returncode == 0
    assert json.loads(rsearch_miss.stdout)["hits"] == []

    # Check on-disk cabinet files have ZERO private text
    ndir = Path(stamps_obj["path"])
    for fname in ["rosedoc.yaml", "file.md", "meta.yaml", "cu-tags.yaml"]:
        txt = (ndir / fname).read_text(encoding="utf-8")
        assert "What stayed gentle" not in txt
        assert "day notes" not in txt

    # 10. Open clasp (owner UI action), then test write, photo, transcribe, read, lock
    store = DiaryStore(tmp_path)
    store.open_clasp_from_ui()

    rw = run_dry(tmp_path, "write", "today", "--append", "First paragraph here.", "--by", "grok", "--json")
    assert rw.returncode == 0

    ri = run_dry(tmp_path, "write", "today", "--insert", "Inserted paragraph.", "--after", "1", "--by", "grok", "--json")
    assert ri.returncode == 0

    # --replace without --owner-asked refused
    rr_no = run_dry(tmp_path, "write", "today", "--replace", "Replaced body.")
    assert rr_no.returncode == 4
    rr_yes = run_dry(tmp_path, "write", "today", "--replace", "Replaced body.", "--owner-asked", "--json")
    assert rr_yes.returncode == 0

    rph = run_dry(tmp_path, "photo", "attach", "today", "--file", str(img_file), "--json")
    assert rph.returncode == 0
    photo_id = json.loads(rph.stdout)["photo"]["id"]

    # Duplicate photo -> already_there
    rph2 = run_dry(tmp_path, "photo", "attach", "today", "--file", str(img_file), "--json")
    assert rph2.returncode == 0
    assert json.loads(rph2.stdout)["status"] == "already_there"

    rtr = run_dry(tmp_path, "transcribe", "today", "--text", "Handwritten note", "--json")
    assert rtr.returncode == 0
    assert json.loads(rtr.stdout)["transcription_state"] == "draft"

    rrd = run_dry(tmp_path, "read", "today", "--json")
    assert rrd.returncode == 0
    rd_obj = json.loads(rrd.stdout)
    assert rd_obj["entry"] == "Replaced body."
    assert rd_obj["prompt"]["text"] == "What stayed gentle today?"

    # Confirm cabinet files STILL never contain entry or transcription text
    for fname in ["rosedoc.yaml", "file.md", "meta.yaml", "cu-tags.yaml"]:
        txt = (ndir / fname).read_text(encoding="utf-8")
        assert "Replaced body" not in txt
        assert "Handwritten note" not in txt

    # Photo remove requires --owner-asked
    assert run_dry(tmp_path, "photo", "remove", "today", photo_id).returncode == 4
    assert run_dry(tmp_path, "photo", "remove", "today", photo_id, "--owner-asked").returncode == 0

    # Volume new, rename, trash
    rvn = run_dry(tmp_path, "volume", "new", "Kraft Bujo", "--era", "Bujo", "--from", "2018", "--to", "2019", "--cover", "kraft-bujo", "--json")
    assert rvn.returncode == 0
    vid = json.loads(rvn.stdout)["volume"]["id"]
    assert run_dry(tmp_path, "volume", "rename", vid, "--title", "Kraft Bullet Journal").returncode == 0
    assert run_dry(tmp_path, "volume", "trash", vid).returncode == 4
    assert run_dry(tmp_path, "volume", "trash", vid, "--owner-asked").returncode == 0

    # Lock works and re-clasps
    rlk = run_dry(tmp_path, "lock", "--json")
    assert rlk.returncode == 0
    assert json.loads(rlk.stdout)["clasp"] == "clasped"
    assert run_dry(tmp_path, "read", "today").returncode == 3


def test_http_server_clasp_guard(tmp_path: Path):
    store = DiaryStore(tmp_path)
    store.reset_clasp_on_boot()
    store.prompt_set("Server test prompt", by="grok")

    class H(DiaryHandler):
        pass
    H.store = store
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/api/night?target=today") as r:
            d = json.loads(r.read().decode())
            assert d["clasped"] is True
            assert "entry" not in d["night"]
            assert "prompt" not in d["night"]

        # Opening without UI header is 403
        req = urllib.request.Request(f"{base}/api/clasp/open", data=b"{}", method="POST", headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req)
        assert exc.value.code == 403

        # Opening with UI header works
        req2 = urllib.request.Request(
            f"{base}/api/clasp/open",
            data=b"{}",
            method="POST",
            headers={"Content-Type": "application/json", "X-RoseDiary-UI": "1"},
        )
        with urllib.request.urlopen(req2) as r:
            assert json.loads(r.read().decode())["clasp"] == "open"

        with urllib.request.urlopen(f"{base}/api/night?target=today") as r:
            d2 = json.loads(r.read().decode())
            assert d2["clasped"] is False
            assert d2["night"]["prompt"]["text"] == "Server test prompt"
    finally:
        srv.shutdown()
        srv.server_close()
