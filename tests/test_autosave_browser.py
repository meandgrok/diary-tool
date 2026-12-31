"""Regression tests: one diary window autosaves repeatedly without conflicting with itself."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "prod"))

from dry_sys.server import DiaryHandler
from dry_sys.store import DiaryStore

sync_api = pytest.importorskip("playwright.sync_api")


def dry(store_dir, *args):
    r = subprocess.run(
        [sys.executable, str(ROOT / "dry.py"), "--store", str(store_dir), *args],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    return r


@pytest.fixture
def diary(tmp_path):
    store = DiaryStore(tmp_path)
    store.reset_clasp_on_boot()
    dry(tmp_path, "prompt", "set", "--text", "What expanded today?", "--by", "grok")

    class H(DiaryHandler):
        pass

    H.store = store
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with sync_api.sync_playwright() as pw:
            try:
                browser = pw.chromium.launch()
            except sync_api.Error as e:
                if "Executable doesn't exist" in str(e):
                    pytest.skip("Playwright Chromium is not installed")
                raise
            try:
                yield Diary(store, browser, f"http://127.0.0.1:{srv.server_address[1]}", tmp_path)
            finally:
                browser.close()
    finally:
        srv.shutdown()
        srv.server_close()


class Diary:
    def __init__(self, store, browser, url, path):
        self.store, self.browser, self.url, self.path = store, browser, url, path
        self.writes = {}
        self.errors = []

    def open(self, skin="dark"):
        page = self.browser.new_page(viewport={"width": 1236, "height": 796})
        writes = []
        self.writes[page] = writes

        def response(r):
            if r.url.endswith("/api/entry/write"):
                body = json.loads(r.request.post_data)
                try:
                    data = r.json()
                except Exception:
                    data = {}
                writes.append({"base": body.get("base_rev"), "text": body.get("text"),
                               "status": r.status, "rev": data.get("entry_rev")})

        page.on("response", response)
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.goto(f"{self.url}/?skin={skin}")
        page.locator("#btn-unlatch, #entry-textarea").first.wait_for()
        if page.locator("#btn-unlatch").count():
            page.locator("#btn-unlatch").click()
        page.locator("#entry-textarea").click()
        page.evaluate("() => { window.__editor = document.getElementById('entry-textarea'); }")
        return page

    def disk(self):
        return self.store.read_night("today")

    def hold(self, page, url):
        """Hold responses after the server has handled them, to simulate a slow response."""
        fragment = url.replace("**", "").replace("*", "")
        page.evaluate("""fragment => {
          if (!window.__originalFetch) window.__originalFetch = window.fetch;
          const original = window.__originalFetch;
          const gate = window.__gate = { held: [], active: true };
          window.fetch = async (input, opts) => {
            const res = await original(input, opts);
            if (gate.active && String(input).includes(fragment)) {
              await new Promise(resolve => gate.held.push(resolve));
            }
            return res;
          };
        }""", fragment)

        class Held:
            def __bool__(self):
                return page.evaluate("window.__gate.held.length > 0")

        def stop():
            page.evaluate("""() => {
              const gate = window.__gate;
              gate.active = false;
              window.fetch = window.__originalFetch;
              gate.held.splice(0).forEach(resolve => resolve());
            }""")

        return Held(), stop


def wait_until(page, predicate, timeout=6000):
    waited = 0
    while not predicate():
        if waited >= timeout:
            raise AssertionError("Timed out waiting for diary")
        page.wait_for_timeout(25)
        waited += 25


def editor(page):
    return page.evaluate("""() => {
      const e = document.getElementById('entry-textarea');
      return {
        value: e && e.value,
        focused: !!e && document.activeElement === e,
        same: e === window.__editor,
        start: e && e.selectionStart,
        end: e && e.selectionEnd,
        conflict: !!document.querySelector('.dry-conflict'),
        status: document.getElementById('save-status')?.textContent,
      };
    }""")


def select(page, start, end=None, direction="none"):
    page.locator("#entry-textarea").evaluate(
        "(e, s) => { e.focus(); e.setSelectionRange(s[0], s[1], s[2]); }",
        [start, start if end is None else end, direction],
    )


def settled(diary, page, expected):
    wait_until(page, lambda: diary.disk()["entry"] == expected or editor(page)["conflict"])
    page.wait_for_timeout(150)
    st = editor(page)
    assert not st["conflict"], (st, diary.writes[page])
    assert diary.disk()["entry"] == expected, (st, diary.disk(), diary.writes[page])
    assert st["value"] == expected
    assert not diary.errors, diary.errors


@pytest.mark.parametrize("skin", ["dark", "light"])
def test_repeated_autosaves_after_prompt_keep_focus(diary, skin):
    page = diary.open(skin)
    expected = ""
    for i in range(4):
        text = f"Paragraph {i + 1}. "
        page.keyboard.type(text, delay=10)
        expected += text
        settled(diary, page, expected)
        st = editor(page)
        assert st["focused"] and st["start"] == len(expected), st
    # The background poll sees every saved entry. It must not rebuild the editor.
    select(page, 2, 7, "backward")
    page.wait_for_timeout(3000)
    st = editor(page)
    assert st["focused"] and (st["start"], st["end"]) == (2, 7), st
    assert st["same"], "background refresh replaced the writing area"
    assert page.evaluate("document.getElementById('entry-textarea').selectionDirection") == "backward"
    writes = diary.writes[page]
    assert [w["status"] for w in writes] == [200] * 4, writes
    assert [w["base"] for w in writes] == [0, 1, 2, 3], writes
    assert "conflict" not in [h["kind"] for h in diary.store.entry_history("today")]


def test_typing_during_repeated_inflight_saves(diary):
    page = diary.open()
    expected = ""
    for i in range(3):
        held, stop = diary.hold(page, "**/api/entry/write")
        page.keyboard.type(f"a{i}", delay=10)
        expected += f"a{i}"
        wait_until(page, lambda: bool(held))
        page.keyboard.type(f"b{i}", delay=10)
        expected += f"b{i}"
        # Let the debounce timer queue another save behind the held one.
        page.wait_for_timeout(550)
        page.keyboard.type(f"c{i}", delay=10)
        expected += f"c{i}"
        page.locator("#entry-textarea").dispatch_event("blur")
        select(page, 1)
        stop()
        wait_until(page, lambda: editor(page)["conflict"] or (
            diary.disk()["entry"] == expected and editor(page)["status"] == "Saved · private roseDOC"))
        settled(diary, page, expected)
        st = editor(page)
        assert st["focused"] and st["start"] == 1, st
        select(page, len(expected))
    writes = diary.writes[page]
    assert len(writes) >= 6
    assert all(w["status"] == 200 for w in writes), writes
    assert [w["base"] for w in writes] == list(range(len(writes))), writes


def test_continuous_fast_typing(diary):
    page = diary.open()
    expected = "I keep writing without stopping and every letter should land on tonight's page. " * 2
    page.keyboard.type(expected, delay=30)
    settled(diary, page, expected)
    assert editor(page)["focused"]
    writes = diary.writes[page]
    assert len(writes) >= 3, writes
    assert all(w["status"] == 200 for w in writes), writes


def test_stale_background_refresh_does_not_undo_own_save(diary):
    page = diary.open()
    page.keyboard.type("First")
    settled(diary, page, "First")

    # Allow the initial polling cycle to establish its baseline.
    with page.expect_response(lambda r: r.url.endswith("/api/status"), timeout=5000):
        pass
    page.wait_for_timeout(100)
    held, stop = diary.hold(page, "/api/night?")
    dry(diary.path, "prompt", "set", "--text", "What do you remember about tonight?", "--replace", "--by", "grok")
    wait_until(page, lambda: bool(held))  # snapshot at revision 1
    page.keyboard.type(" second")
    settled(diary, page, "First second")
    # The user moves the cursor while the old refresh is still in flight.
    select(page, 3)
    stop()
    page.wait_for_timeout(200)
    st = editor(page)
    assert st["focused"] and st["start"] == 3 and st["value"] == "First second", st
    select(page, len("First second"))
    page.keyboard.type(" third")
    settled(diary, page, "First second third")
    assert all(w["status"] == 200 for w in diary.writes[page]), diary.writes[page]


def test_background_refresh_keeps_typing_during_fetch_and_prompt_updates(diary):
    page = diary.open()
    page.keyboard.type("Start")
    settled(diary, page, "Start")
    # Allow the initial polling cycle to establish its baseline.
    with page.expect_response(lambda r: r.url.endswith("/api/status"), timeout=5000):
        pass
    page.wait_for_timeout(100)
    held, stop = diary.hold(page, "/api/night?")
    dry(diary.path, "prompt", "set", "--text", "What do you remember about tonight?", "--replace", "--by", "grok")
    wait_until(page, lambda: bool(held))
    page.keyboard.type(" typed while fetching")
    stop()
    settled(diary, page, "Start typed while fetching")
    assert editor(page)["focused"]

    dry(diary.path, "prompt", "set", "--text", "A new question for tonight", "--replace", "--by", "grok")
    wait_until(page, lambda: "A new question for tonight" in page.locator("#prompt-display").inner_text())
    st = editor(page)
    assert st["focused"] and st["value"] == "Start typed while fetching", st
    page.keyboard.type("!")
    settled(diary, page, "Start typed while fetching!")


def test_real_second_window_still_conflicts(diary):
    first = diary.open()
    first.keyboard.type("Shared beginning")
    settled(diary, first, "Shared beginning")
    second = diary.open()

    select(first, len("Shared beginning"))
    first.keyboard.type(" from first window")
    settled(diary, first, "Shared beginning from first window")

    select(second, len("Shared beginning"))
    second.keyboard.type(" from second window")
    second.locator(".dry-conflict").wait_for()
    sheet = second.locator(".dry-conflict").inner_text()
    assert "This page was changed in another window" in sheet
    assert "Shared beginning from first window" in sheet
    assert "Shared beginning from second window" in sheet
    assert diary.disk()["entry"] == "Shared beginning from first window"
    assert any(h["text"] == "Shared beginning from second window" and h["kind"] == "conflict"
               for h in diary.store.entry_history("today"))

    second.locator("#btn-conflict-both").click()
    combined = "Shared beginning from first window\n\nShared beginning from second window"
    wait_until(second, lambda: diary.disk()["entry"] == combined)
    second.locator(".dry-conflict").wait_for(state="detached")
    select(second, len(combined))
    second.keyboard.type("!")
    settled(diary, second, combined + "!")




def test_external_change_during_inflight_save_still_conflicts(diary):
    page = diary.open()
    held, stop = diary.hold(page, "**/api/entry/write")
    page.keyboard.type("Mine")
    wait_until(page, lambda: bool(held))
    page.keyboard.type(" and more")
    diary.store.write_entry("today", "set", "Written in another window", from_ui=True,
                            base_rev=diary.disk()["entry_rev"])
    stop()
    page.locator(".dry-conflict").wait_for()
    assert diary.disk()["entry"] == "Written in another window"
    assert "Mine and more" in page.locator(".dry-conflict").inner_text()


@pytest.mark.parametrize("skin", ["dark", "light"])
def test_narrow_popout_has_themed_scrollbars_and_no_sideways_overflow(diary, skin):
    page = diary.open(skin)
    page.locator("#entry-textarea").fill("\n".join(f"Line {i}: a quiet night." for i in range(40)))
    settled(diary, page, page.locator("#entry-textarea").input_value())
    page.set_viewport_size({"width": 670, "height": 600})
    page.goto(diary.url + "/?pop=1&skin=" + skin)
    page.locator("#entry-textarea").wait_for()
    page.wait_for_timeout(500)

    result = page.evaluate("""() => {
      const root = getComputedStyle(document.documentElement);
      const probe = document.createElement('span');
      probe.style.color = root.getPropertyValue('--dex-scroll-thumb');
      document.body.appendChild(probe);
      const thumb = getComputedStyle(probe).color;
      probe.style.color = root.getPropertyValue('--dex-scroll-track');
      const track = getComputedStyle(probe).color;
      probe.style.color = root.getPropertyValue('--dex-scroll-thumb-hover');
      const hover = getComputedStyle(probe).color;
      probe.remove();

      const elements = [document.documentElement, document.body,
        document.querySelector('#entry-textarea'), document.querySelector('.dry-canvas')];
      return {
        expected: thumb + ' ' + track,
        thumb, hover,
        bars: elements.map(e => ({
          width: getComputedStyle(e).scrollbarWidth,
          color: getComputedStyle(e).scrollbarColor,
          webkitWidth: getComputedStyle(e, '::-webkit-scrollbar').width,
          webkitThumb: getComputedStyle(e, '::-webkit-scrollbar-thumb').backgroundColor,
          webkitTrack: getComputedStyle(e, '::-webkit-scrollbar-track').backgroundColor,
        })),
        outerOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        bodyOverflow: document.body.scrollWidth - document.body.clientWidth,
        canvasOverflow: document.querySelector('.dry-canvas').scrollWidth -
                        document.querySelector('.dry-canvas').clientWidth,
        coverRight: document.querySelector('.dry-folio-cover').getBoundingClientRect().right,
        viewport: innerWidth,
      };
    }""")
    assert result["thumb"] != result["hover"], result
    for bar in result["bars"]:
        assert bar["width"] == "thin", result
        assert bar["color"] == result["expected"], result
        assert bar["webkitWidth"] == "8px", result
        assert bar["webkitThumb"] == result["thumb"], result
    assert result["outerOverflow"] <= 0, result
    assert result["bodyOverflow"] <= 0, result
    assert result["canvasOverflow"] <= 0, result
    assert result["coverRight"] <= result["viewport"], result


@pytest.mark.parametrize("external", [False, True])
def test_retry_after_save_reached_disk_but_response_failed(diary, external):
    page = diary.open()
    page.evaluate("""() => {
      const original = window.fetch;
      let failed = false;
      window.fetch = async (input, opts) => {
        const res = await original(input, opts);
        if (!failed && String(input).endsWith('/api/entry/write')) {
          failed = true;
          window.__failedAfterSave = true;
          return new Response(JSON.stringify({ok:false,error:'Temporary failure'}), {
            status:500, headers:{'Content-Type':'application/json'}
          });
        }
        return res;
      };
    }""")
    page.keyboard.type("Saved before the error")
    wait_until(page, lambda: page.evaluate("!!window.__failedAfterSave"))
    if external:
        diary.store.write_entry("today", "set", "Another window wrote this", from_ui=True,
                                base_rev=diary.disk()["entry_rev"])
    page.keyboard.type(" and continued")
    if external:
        page.locator(".dry-conflict").wait_for(timeout=8000)
        assert diary.disk()["entry"] == "Another window wrote this"
        assert "Saved before the error and continued" in page.locator(".dry-conflict").inner_text()
    else:
        wait_until(page, lambda: diary.disk()["entry"] == "Saved before the error and continued"
                   or page.locator(".dry-conflict").count(), timeout=8000)
        settled(diary, page, "Saved before the error and continued")
