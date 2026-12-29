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
