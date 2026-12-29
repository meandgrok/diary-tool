import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "prod"))
from dry_sys.store import DiaryStore


def test_removed_photo_stays_in_clasped_trash(tmp_path):
    s = DiaryStore(tmp_path)
    s.open_clasp_from_ui()
    data = b"\x89PNG\r\n\x1a\ninvented photo"
    ph = s.photo_attach("today", file_bytes=data, filename="page.png")["photo"]
    s.photo_remove("today", ph["id"], from_ui=True)
    files = [p for p in s.trash_dir.rglob("*") if p.is_file()]
    assert len(files) == 1
    assert files[0].parts[-3:] == ("clasped", "photos", ph["filename"])
    assert files[0].read_bytes() == data


def test_existing_trashed_photos_move_once_without_loss(tmp_path):
    s = DiaryStore(tmp_path)
    old = s.trash_dir / "20261228-230900" / "2026-12-21.rosedoc"
    old.mkdir(parents=True)
    (old / "ph-c3e32a97.png").write_bytes(b"old loose photo")
    (old / "ph-11111111.jpg").write_bytes(b"collision photo")
    safe = old / "clasped" / "photos"
    safe.mkdir(parents=True)
    (safe / "ph-11111111.jpg").write_bytes(b"already protected")

    # Whole trashed nights keep their public stamps.
    s.ensure_night("2026-12-20")
    s.trash_night("2026-12-20", owner_asked=True)

    DiaryStore(tmp_path)
    first = {str(p.relative_to(s.trash_dir)): p.read_bytes() for p in s.trash_dir.rglob("*") if p.is_file()}
    assert (safe / "ph-c3e32a97.png").read_bytes() == b"old loose photo"
    assert (safe / "ph-11111111.jpg").read_bytes() == b"already protected"
    assert sorted(p.read_bytes() for p in safe.iterdir()) == sorted(
        [b"old loose photo", b"already protected", b"collision photo"]
    )
    assert not [p for p in old.iterdir() if p.is_file()]
    assert list(s.trash_dir.glob("*/vol-01-winter-2026/2026-12-20.rosedoc/meta.yaml"))
    DiaryStore(tmp_path)
    second = {str(p.relative_to(s.trash_dir)): p.read_bytes() for p in s.trash_dir.rglob("*") if p.is_file()}
    assert second == first


@pytest.mark.parametrize("shared", ["dry-shared-old-id", "crate.0123456789ABCDEF"])
def test_duplicate_crates_become_unique_and_keep_first(tmp_path, shared):
    import re
    import yaml
    from dry_sys.store import _cabinet_crate

    s = DiaryStore(tmp_path)
    s.open_clasp_from_ui()
    nights = [s.ensure_night(d) for d in ("2026-12-20", "2026-12-21")]
    for i, n in enumerate(nights):
        s.write_entry(n.name[:-len(".rosedoc")], "set", f"Invented private text {i}", from_ui=True)
        rd = yaml.safe_load((n / "rosedoc.yaml").read_text())
        rd["crate"] = shared
        (n / "rosedoc.yaml").write_text(yaml.safe_dump(rd, sort_keys=False))
    private = {str(p): p.read_bytes() for n in nights for p in (n / "clasped").rglob("*") if p.is_file()}

    DiaryStore(tmp_path)
    ids = [yaml.safe_load((n / "rosedoc.yaml").read_text())["crate"] for n in nights]
    expected = shared if shared.startswith("crate.") else _cabinet_crate(shared)
    assert ids[0] == expected
    assert ids[1] != ids[0]
    assert all(re.fullmatch(r"crate\.[0-9A-Fa-f]{16}", x) for x in ids)
    DiaryStore(tmp_path)
    assert [yaml.safe_load((n / "rosedoc.yaml").read_text())["crate"] for n in nights] == ids
    assert private == {str(p): p.read_bytes() for n in nights for p in (n / "clasped").rglob("*") if p.is_file()}


def test_conversion_backup_is_original_hidden_and_one_time(tmp_path, monkeypatch):
    s = DiaryStore(tmp_path)
    n = s.ensure_night("2026-12-20")
    unchanged = s.ensure_night("2026-12-21")
    backup = tmp_path / ".diary-conversion-backup"
    DiaryStore(tmp_path)
    assert not backup.exists()

    meta = b"# keep this comment\nio:\n  fields:\n    diary.date: '2026-12-20'\n"
    rd = b"# original stamp\ntitle: Invented night\ncrate: dry-old\nkind: diary\n"
    (n / "meta.yaml").write_bytes(meta)
    (n / "rosedoc.yaml").write_bytes(rd)

    original_write = DiaryStore._backup_before_conversion
    def fail(self, files):
        raise OSError("backup failed")
    monkeypatch.setattr(DiaryStore, "_backup_before_conversion", fail)
    with pytest.raises(OSError):
        DiaryStore(tmp_path)
    assert (n / "meta.yaml").read_bytes() == meta
    assert (n / "rosedoc.yaml").read_bytes() == rd
    monkeypatch.setattr(DiaryStore, "_backup_before_conversion", original_write)

    s = DiaryStore(tmp_path)
    saved = backup / "backup.rosedoc" / "clasped" / "volumes" / n.parent.name / "2026-12-20.night-backup"
    assert (saved / "meta.yaml").read_bytes() == meta
    assert (saved / "rosedoc.yaml").read_bytes() == rd
    files = [p for p in backup.rglob("*") if p.is_file()]
    assert len(files) == 2
    assert all("clasped" in p.parts for p in files)
    assert not any(p.name.endswith(".rosedoc") and (p / "rosedoc.yaml").exists() for p in backup.rglob("*"))

    (n / "meta.yaml").write_bytes(b"io:\n  fields:\n    diary.date: '2026-12-19'\n")
    (unchanged / "rosedoc.yaml").write_text("title: second\ncrate: another-old\n")
    DiaryStore(tmp_path)
    assert (saved / "meta.yaml").read_bytes() == meta
    assert (saved / "rosedoc.yaml").read_bytes() == rd
    assert ".diary-conversion-backup/" in (ROOT / "README.md").read_text()


NODE_RUNNER = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const src = fs.readFileSync(process.argv[1], 'utf8');
const listeners = {};
let flushed = 0, applied = [];
const ctx = {
  window: {addEventListener: (name, fn) => { (listeners[name] ||= []).push(fn); }},
  document: {getElementById: () => null},
  state: {draft: null, conflict: null, offline: false, status: {clasp: 'open'}},
  flushOnLeave: () => { flushed++; },
  applySkin: mode => { applied.push(mode); ctx.state.skin = mode; },
};
vm.createContext(ctx);
function part(a,b) {
  const i=src.indexOf(a), j=src.indexOf(b,i);
  assert(i>=0 && j>i, a);
  return src.slice(i,j);
}
vm.runInContext(part('  function hasUnsaved()', '  function reportDirty()'),ctx);
vm.runInContext(part('  // Host postMessage listener', '  function toastFromStatus'),ctx);
vm.runInContext(part('  window.addEventListener("beforeunload"', '  document.addEventListener("visibilitychange"'),ctx);
function leave() {
  const ev={defaultPrevented:false,preventDefault(){this.defaultPrevented=true;}};
  for(const fn of listeners.beforeunload) fn(ev);
  return ev.defaultPrevented;
}
function skin(skin) {
  for(const fn of listeners.message) fn({data:{desk:'cc.srf',t:'skin',skin,override:false}});
}
if(process.argv[2]==='leave') {
  assert.equal(leave(),false);
  ctx.state.offline=true;
  assert.equal(leave(),false);
  ctx.state.draft={dirty:true,text:'invented'};
  assert.equal(leave(),true);
  assert.equal(flushed,1);
  ctx.state.draft.dirty=false;
  ctx.state.offline=false;
  assert.equal(leave(),false);
  ctx.state.conflict={mine:'a',theirs:'b'};
  assert.equal(leave(),true);
} else {
  skin({code:'cc.dxl',name:'DEX_LIGHT',label:'Solar Alabaster',scheme:'light',v:1});
  assert.equal(ctx.state.skin,'light');
  skin({code:'cc.dex',name:'DEX_DARK',label:'Orbital Obsidian',scheme:'dark',v:1});
  assert.equal(ctx.state.skin,'dark');
  skin({code:'custom',scheme:'light'});
  assert.equal(ctx.state.skin,'light');
  skin('dark');
  assert.equal(ctx.state.skin,'dark');
}
"""


@pytest.mark.parametrize("case", ["leave", "skin"])
def test_frontend_leave_warning_and_host_skin(case):
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    r = subprocess.run([node, "-e", NODE_RUNNER, str(ROOT / "prod/dry_sys/static/app.js"), case],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_transcription_button_and_kraft_styles():
    css = (ROOT / "prod/dry_sys/static/app.css").read_text()
    assert "#btn-transcribe { flex: 0 0 auto; white-space: nowrap; }" in css
    start = css.index('.dry-vol-book[data-cover="kraft-bujo"] .dry-vol-book-era,\n'
                      '.dry-vol-book[data-cover="kraft-bujo"] .dry-vol-book-era *')
    block = css[start:css.index("}", start)]
    assert "color: #FFFFFF;" in block

    def lum(h):
        vals = [int(h[i:i+2], 16) / 255 for i in (0, 2, 4)]
        vals = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in vals]
        return .2126*vals[0] + .7152*vals[1] + .0722*vals[2]
    assert 1.05 / (lum("6E5638") + .05) >= 4.5


def test_readme_documents_local_header_limit():
    readme = (ROOT / "README.md").read_text()
    assert "local program can still send those headers itself and fake the clasp header" in readme
