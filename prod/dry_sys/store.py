"""roseDIARY store: roseDOC folders with stamps-only cabinet privacy and clasped/ payload."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import yaml

from .moon import moon_for_date

def _atomic_json(path: Path, data: Any) -> None:
    # Concurrent requests must never share a temporary file.
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


AUTO_LOCK_SECONDS = 600  # 10 minutes idle auto-lock

CLASP_LOCKED_MSG = "The diary is clasped. Only the owner opens the clasp in roseDIARY."

COVER_PRESETS = {
    "midnight-folio": {"label": "Midnight Folio", "material": "Obsidian leather & gilt"},
    "kraft-bujo": {"label": "Kraft Paperboard", "material": "Kraft paperboard · Bujo"},
    "oxblood-cloth": {"label": "Oxblood Cloth", "material": "Oxblood bookcloth"},
    "spiral-wash": {"label": "Spiral Watercolor", "material": "Wire-o spiral · Watercolor"},
    "sage-linen": {"label": "Sage Linen", "material": "Woven sage bookcloth"},
    "rose-linen": {"label": "Rose Linen", "material": "Dusty-rose bookcloth"},
}


class DiaryError(Exception):
    exit_code: int = 1


class ClaspLockedError(DiaryError):
    exit_code: int = 3


class PromptExistsError(DiaryError):
    exit_code: int = 2


class OwnerAskedError(DiaryError):
    exit_code: int = 4


class NotFoundError(DiaryError):
    exit_code: int = 5


class RevisionConflictError(DiaryError):
    """A save was based on an older revision; disk was not changed."""



class EditingConflictError(DiaryError):
    exit_code: int = 6


def _now_local() -> _dt.datetime:
    return _dt.datetime.now().astimezone()


def today_str() -> str:
    return _now_local().strftime("%Y-%m-%d")


def format_date_title(date_str: str) -> str:
    """Mon, Dec 28, 2026"""
    dt = _dt.date.fromisoformat(date_str)
    return f"{dt.strftime('%a, %b')} {dt.day}, {dt.year}"


def format_date_long(date_str: str) -> str:
    """December 28, 2026"""
    dt = _dt.date.fromisoformat(date_str)
    return f"{dt.strftime('%B')} {dt.day}, {dt.year}"


def format_weekday(date_str: str) -> str:
    dt = _dt.date.fromisoformat(date_str)
    return dt.strftime("%A").upper()


def format_time_12h(dt: Optional[_dt.datetime] = None) -> str:
    d = dt or _now_local()
    h = d.hour % 12 or 12
    ampm = "AM" if d.hour < 12 else "PM"
    return f"{h}:{d.minute:02d} {ampm}"


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or "volume"


def _yaml_dump(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def _yaml_load(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8")
    return yaml.safe_load(raw) or {}


def _cover_markdown(title: str) -> str:
    return (
        f"---\n"
        f'title: "{title}"\n'
        f"kind: diary\n"
        f"---\n\n"
        f"This diary page is private. Its stamps are visible here; the entry opens only in roseDIARY.\n"
    )


_ENTRY_LOCK = threading.RLock()


STAMP_ORDER = [
    "diary.date", "diary.moon", "diary.moon_illum", "diary.volume", "diary.volume_title",
    "diary.era", "diary.page", "diary.source", "diary.photos", "diary.transcription",
    "diary.prompt", "diary.privacy",
]
CRATE_OK = re.compile(r"^crate\.[0-9A-Fa-f]{16}$")


def _fields_dict(fields: Any) -> Dict[str, Any]:
    """IO stamp fields as {label: value}. Accepts the cabinet list form and the old mapping form."""
    if isinstance(fields, dict):
        return dict(fields)
    out: Dict[str, Any] = {}
    if isinstance(fields, list):
        for row in fields:
            if isinstance(row, dict) and row.get("label") is not None:
                out[str(row.get("label"))] = row.get("value")
    return out


def _fields_list(fields: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Cabinet list form that sideCAB and datBOX read: [{type, label, value}, ...]."""
    keys = [k for k in STAMP_ORDER if k in fields] + [k for k in fields if k not in STAMP_ORDER]
    return [{"type": "input", "label": str(k), "value": "" if fields[k] is None else str(fields[k])} for k in keys]


def _cabinet_crate(seed: str) -> str:
    return "crate." + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16].upper()


class DiaryStore:
    def __init__(self, root: Optional[Path | str] = None):
        if root is None:
            env_root = os.environ.get("DRY_STORE", "").strip()
            if env_root:
                self.root = Path(env_root).resolve()
            else:
                # Default: <repo_root>/store
                self.root = (Path(__file__).resolve().parent.parent.parent / "store").resolve()
        else:
            self.root = Path(root).resolve()
        self.volumes_dir = self.root / "volumes"
        self.trash_dir = self.root / "_trash"
        self.state_file = self.root / ".clasp_state.json"
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        self.volumes_dir.mkdir(parents=True, exist_ok=True)
        existing = [p for p in self.volumes_dir.iterdir() if p.is_dir() and (p / "volume.yaml").is_file()]
        if not existing:
            self._seed_empty_live_volume()
        if not self.state_file.is_file():
            self._save_state(self._default_state())
        self._migrate_trashed_photos()
        self._migrate_cabinet_format()

    def _seed_empty_live_volume(self) -> None:
        vol_id = "vol-01-winter-2026"
        vdir = self.volumes_dir / vol_id
        vdir.mkdir(parents=True, exist_ok=True)
        meta = {
            "id": vol_id,
            "title": "Winter 2026",
            "era": "2026 · Nightly",
            "from": "2026-12-01",
            "to": "present",
            "cover": "midnight-folio",
            "pages": 0,
            "transcribed": 0,
            "source": "typed",
            "live": True,
            "order": 1,
            "roman": "I",
        }
        (vdir / "volume.yaml").write_text(_yaml_dump(meta), encoding="utf-8")

    def _trashed_photo_dest(self, ndir: Path, filename: str) -> Path:
        """Return an unused destination for a removed photo, inside clasped/photos."""
        folder = ndir / "clasped" / "photos"
        for part in (self.trash_dir, ndir.parent, ndir, ndir / "clasped", folder):
            if part.is_symlink():
                raise DiaryError("Removed photos cannot be stored through a linked trash folder.")
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / filename
        n = 1
        while dest.exists() or dest.is_symlink():
            original = Path(filename)
            dest = folder / f"{original.stem}-{n}{original.suffix}"
            n += 1
        return dest

    def _migrate_trashed_photos(self) -> None:
        """Move photos that earlier versions left loose in _trash/<stamp>/<night>.rosedoc/."""
        with _ENTRY_LOCK:
            if not self.trash_dir.is_dir() or self.trash_dir.is_symlink():
                return
            for night in sorted(self.trash_dir.glob("*/*.rosedoc")):
                if night.is_symlink() or night.parent.is_symlink() or not night.is_dir():
                    continue
                for item in sorted(night.iterdir()):
                    if item.is_symlink() or item.is_file():
                        dest = self._trashed_photo_dest(night, item.name)
                        os.rename(str(item), str(dest))

    def _backup_before_conversion(self, files: List[Path]) -> None:
        """Keep original bytes of changed stamp files. Never overwrite an earlier backup."""
        backup = self.root / ".diary-conversion-backup"
        base = backup / "backup.rosedoc" / "clasped"
        for part in (backup, backup / "backup.rosedoc", base):
            if part.is_symlink():
                raise DiaryError("Cannot back up the diary through a linked backup folder.")
        first = not backup.exists()
        staging = None
        if first:
            import tempfile
            staging = Path(tempfile.mkdtemp(prefix=".diary-conversion-", dir=str(self.root)))
            base = staging / "backup.rosedoc" / "clasped"
        try:
            for src in files:
                rel = src.relative_to(self.root)
                parts = [part[:-len(".rosedoc")] + ".night-backup" if part.endswith(".rosedoc") else part
                         for part in rel.parts]
                dest = base.joinpath(*parts)
                # Check every directory before writing, including on later additions.
                cur = base
                for part in (None, *parts[:-1]):
                    if part is not None:
                        cur = cur / part
                    if cur.is_symlink():
                        raise DiaryError("Cannot back up the diary through a linked backup folder.")
                if dest.exists():
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                if dest.read_bytes() != src.read_bytes():
                    raise DiaryError("The diary backup did not match the original file.")
            if staging is not None:
                staging.rename(backup)
        except Exception:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
            raise

    def _migrate_cabinet_format(self) -> None:
        """Rewrite stamp files of existing nights into the cabinet formats sideCAB and datBOX read.
        Stamps only: clasped/ is never touched."""
        with _ENTRY_LOCK:
            try:
                vols = sorted(p for p in self.volumes_dir.iterdir() if p.is_dir())
            except OSError:
                return
            changes: List[Tuple[Path, str]] = []
            seen: Set[str] = set()
            converted_owners: Dict[str, Path] = {}
            reserved: Set[str] = set()
            docs = [d for v in vols for d in self._volume_doc_dirs(v)]

            # Reserve existing identifiers so a newly generated duplicate repair id cannot take one.
            for d in docs:
                try:
                    rd = _yaml_load(d / "rosedoc.yaml")
                    crate = str((rd or {}).get("crate") or "")
                    reserved.add((crate if CRATE_OK.match(crate) else _cabinet_crate(crate or str(d.resolve()))).upper())
                    # An id already converted belongs to that night before an old-style night can take it.
                    if CRATE_OK.match(crate):
                        converted_owners.setdefault(crate.upper(), d)
                except Exception:
                    pass

            for d in docs:
                mp = d / "meta.yaml"
                try:
                    if mp.is_file():
                        meta = _yaml_load(mp)
                        io = meta.get("io") if isinstance(meta, dict) else None
                        if isinstance(io, dict) and isinstance(io.get("fields"), dict) and os.access(mp, os.W_OK):
                            io["fields"] = _fields_list(io["fields"])
                            changes.append((mp, _yaml_dump(meta)))
                except Exception:
                    pass
                rp = d / "rosedoc.yaml"
                try:
                    if rp.is_file():
                        rd = _yaml_load(rp)
                        if isinstance(rd, dict):
                            crate = str(rd.get("crate") or "")
                            target = crate if CRATE_OK.match(crate) else _cabinet_crate(crate or str(d.resolve()))
                            owner = converted_owners.get(target.upper())
                            if target.upper() in seen or (owner is not None and owner != d):
                                if not os.access(rp, os.W_OK):
                                    continue
                                target = "crate." + uuid.uuid4().hex[:16].upper()
                                while target.upper() in reserved or target.upper() in seen:
                                    target = "crate." + uuid.uuid4().hex[:16].upper()
                            seen.add(target.upper())
                            if target != crate and os.access(rp, os.W_OK):
                                rd["crate"] = target
                                changes.append((rp, _yaml_dump(rd)))
                except Exception:
                    continue

            if not changes:
                return
            # Fail closed: if the backup cannot be saved, leave the store unconverted.
            self._backup_before_conversion([path for path, _ in changes])
            for path, content in changes:
                try:
                    path.write_text(content, encoding="utf-8")
                except OSError:
                    continue

    def _default_state(self) -> Dict[str, Any]:
        return {
            "clasp": "clasped",
            "last_activity": time.time(),
            "editing": False,
            "editing_night": None,
            "active_view": {"mode": "night", "target": today_str(), "volume": None},
            "view_seq": 0,
            "last_toast": None,
        }

    def _load_state(self) -> Dict[str, Any]:
        if not self.state_file.is_file():
            st = self._default_state()
            self._save_state(st)
            return st
        try:
            st = json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception:
            st = self._default_state()
        # Enforce 10-minute idle auto-lock
        if st.get("clasp") == "open":
            last = float(st.get("last_activity") or 0)
            if time.time() - last > AUTO_LOCK_SECONDS:
                st["clasp"] = "clasped"
                st["editing"] = False
                st["editing_night"] = None
                self._save_state(st)
        return st

    def _save_state(self, st: Dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        _atomic_json(self.state_file, st)

    def reset_clasp_on_boot(self) -> None:
        """Called when the ROM server starts: diary always opens clasped."""
        st = self._load_state()
        st["clasp"] = "clasped"
        st["editing"] = False
        st["editing_night"] = None
        st["last_activity"] = time.time()
        self._save_state(st)

    def is_clasped(self) -> bool:
        return self._load_state().get("clasp", "clasped") != "open"

    def touch_activity(self) -> Dict[str, Any]:
        st = self._load_state()
        st["last_activity"] = time.time()
        self._save_state(st)
        return st

    def open_clasp_from_ui(self) -> Dict[str, Any]:
        """Owner clicked Unlatch clasp in the roseDIARY window. Never exposed to CLI."""
        st = self._load_state()
        st["clasp"] = "open"
        st["last_activity"] = time.time()
        self._save_state(st)
        return st

    def lock_clasp(self) -> Tuple[bool, Dict[str, Any]]:
        st = self._load_state()
        was_clasped = st.get("clasp") != "open"
        st["clasp"] = "clasped"
        st["editing"] = False
        st["editing_night"] = None
        st["last_activity"] = time.time()
        self._save_state(st)
        return (not was_clasped), st

    def set_editing(self, editing: bool, night_id: Optional[str] = None) -> Dict[str, Any]:
        st = self._load_state()
        st["editing"] = bool(editing)
        st["editing_night"] = night_id if editing else None
        st["last_activity"] = time.time()
        self._save_state(st)
        return st

    def require_open(self) -> None:
        if self.is_clasped():
            raise ClaspLockedError(CLASP_LOCKED_MSG)

    # ---------- Volumes ----------

    def _roman(self, n: int) -> str:
        vals = [(10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]
        out = []
        rem = max(1, n)
        for v, sym in vals:
            while rem >= v:
                out.append(sym)
                rem -= v
        return "".join(out)

    def list_volumes(self) -> List[Dict[str, Any]]:
        vols: List[Dict[str, Any]] = []
        if not self.volumes_dir.is_dir():
            return vols
        for p in sorted(self.volumes_dir.iterdir()):
            if not p.is_dir():
                continue
            vy = p / "volume.yaml"
            if not vy.is_file():
                continue
            meta = _yaml_load(vy)
            vid = meta.get("id") or p.name
            meta["id"] = vid
            meta["path"] = str(p)
            # Recompute counts from roseDOC folders
            docs = self._volume_doc_dirs(p)
            meta["pages"] = len(docs)
            transcribed = 0
            sources = set()
            for d in docs:
                m = _yaml_load(d / "meta.yaml")
                io_f = _fields_dict((m.get("io") or {}).get("fields"))
                src = io_f.get("diary.source", "typed")
                if src:
                    sources.add(src)
                tr = io_f.get("diary.transcription", "none")
                if tr in ("draft", "verified"):
                    transcribed += 1
            meta["transcribed"] = transcribed
            if len(sources) > 1 or "typed+paper_photo" in sources:
                meta["source"] = "mixed"
            elif "paper_photo" in sources:
                meta["source"] = "paper_photo"
            else:
                meta["source"] = meta.get("source") or "typed"
            vols.append(meta)
        # Order oldest -> newest, live volume always last
        vols.sort(key=lambda v: (1 if v.get("live") else 0, str(v.get("from") or "9999"), int(v.get("order") or 0), v["id"]))
        for idx, v in enumerate(vols, 1):
            v["roman"] = self._roman(idx)
        return vols

    def get_live_volume(self) -> Dict[str, Any]:
        vols = self.list_volumes()
        for v in vols:
            if v.get("live"):
                return v
        return vols[-1]

    def resolve_volume(self, ref: Optional[str]) -> Dict[str, Any]:
        vols = self.list_volumes()
        if not ref or ref in ("live", "current"):
            return self.get_live_volume()
        clean = ref[4:] if ref.startswith("vol:") else ref
        for v in vols:
            if v["id"] == clean or v["id"] == ref or v["title"].lower() == clean.lower():
                return v
        # Prefix match
        matches = [v for v in vols if clean.lower() in v["id"].lower() or clean.lower() in v["title"].lower()]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise DiaryError(f"Ambiguous volume '{ref}': matches {[m['id'] for m in matches]}")
        raise NotFoundError(f"Volume not found: {ref}")

    def create_volume(
        self,
        title: str,
        era: str = "",
        date_from: str = "",
        date_to: str = "",
        cover: str = "sage-linen",
        live: bool = False,
    ) -> Dict[str, Any]:
        title = title.strip()
        if not title:
            raise DiaryError("Volume title is required.")
        if cover not in COVER_PRESETS:
            cover = "sage-linen"
        vols = self.list_volumes()
        num = len(vols) + 1
        slug = _slugify(title)
        vol_id = f"vol-{num:02d}-{slug}"
        while (self.volumes_dir / vol_id).exists():
            num += 1
            vol_id = f"vol-{num:02d}-{slug}"
        vdir = self.volumes_dir / vol_id
        vdir.mkdir(parents=True, exist_ok=True)
        meta = {
            "id": vol_id,
            "title": title,
            "era": era.strip() or (f"{date_from}–{date_to}" if date_from and date_to else "Paper journal"),
            "from": date_from.strip() or today_str()[:4],
            "to": date_to.strip() or ("present" if live else date_from.strip() or today_str()[:4]),
            "cover": cover,
            "pages": 0,
            "transcribed": 0,
            "source": "typed" if live else "paper_photo",
            "live": bool(live),
            "order": num,
        }
        (vdir / "volume.yaml").write_text(_yaml_dump(meta), encoding="utf-8")
        return self.resolve_volume(vol_id)

    def rename_volume(self, ref: str, new_title: str) -> Dict[str, Any]:
        new_title = new_title.strip()
        if not new_title:
            raise DiaryError("New volume title is required.")
        vol = self.resolve_volume(ref)
        vy = Path(vol["path"]) / "volume.yaml"
        meta = _yaml_load(vy)
        meta["title"] = new_title
        vy.write_text(_yaml_dump(meta), encoding="utf-8")
        # Update diary.volume_title stamp on nights inside
        for d in self._volume_doc_dirs(Path(vol["path"])):
            mp = d / "meta.yaml"
            m = _yaml_load(mp)
            io_f = _fields_dict((m.get("io") or {}).get("fields"))
            io_f["diary.volume_title"] = new_title
            m.setdefault("io", {})["fields"] = _fields_list(io_f)
            mp.write_text(_yaml_dump(m), encoding="utf-8")
        return self.resolve_volume(vol["id"])

    def trash_volume(self, ref: str) -> Dict[str, Any]:
        vol = self.resolve_volume(ref)
        if vol.get("live"):
            raise DiaryError("Cannot trash the active live volume.")
        stamp = _now_local().strftime("%Y%m%d-%H%M%S")
        dest = self.trash_dir / stamp / vol["id"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(vol["path"], str(dest))
        return {"trashed": vol["id"], "trash_path": str(dest)}

    # ---------- Nights / Pages (.rosedoc) ----------

    def _volume_doc_dirs(self, vdir: Path) -> List[Path]:
        if not vdir.is_dir():
            return []
        return sorted([p for p in vdir.iterdir() if p.is_dir() and p.name.endswith(".rosedoc")])

    def _night_dir(self, vol_path: Path, doc_key: str) -> Path:
        return vol_path / f"{doc_key}.rosedoc"

    def ensure_night(self, date_str: str, volume_ref: Optional[str] = None) -> Path:
        """Ensure a night .rosedoc exists for YYYY-MM-DD in the given (or live) volume."""
        # Validate date format
        _dt.date.fromisoformat(date_str)
        vol = self.resolve_volume(volume_ref) if volume_ref else self.get_live_volume()
        vdir = Path(vol["path"])
        ndir = self._night_dir(vdir, date_str)
        if not ndir.is_dir():
            self._create_doc_folder(ndir, vol, date_str=date_str, doc_key=date_str)
        return ndir

    def _create_doc_folder(
        self,
        ndir: Path,
        vol: Dict[str, Any],
        date_str: str,
        doc_key: str,
        page_num: Optional[int] = None,
        source: str = "typed",
    ) -> None:
        ndir.mkdir(parents=True, exist_ok=True)
        (ndir / "clasped" / "photos").mkdir(parents=True, exist_ok=True)
        moon = moon_for_date(date_str)
        title = format_date_title(date_str)
        crate_id = "crate." + uuid.uuid4().hex[:16].upper()
        if page_num is None:
            existing = self._volume_doc_dirs(Path(vol["path"]))
            page_num = len(existing)

        rosedoc_yaml = {
            "title": title,
            "crate": crate_id,
            "kind": "diary",
            "id": f"night:{date_str}" if doc_key == date_str else f"page:{vol['id']}:{doc_key}",
        }
        (ndir / "rosedoc.yaml").write_text(_yaml_dump(rosedoc_yaml), encoding="utf-8")
        (ndir / "file.md").write_text(_cover_markdown(title), encoding="utf-8")

        meta_yaml = {
            "io": {
                "fields": {
                    "diary.date": date_str,
                    "diary.moon": moon["name"],
                    "diary.moon_illum": moon["illum_label"],
                    "diary.volume": vol["id"],
                    "diary.volume_title": vol["title"],
                    "diary.era": vol.get("era") or "",
                    "diary.page": str(page_num),
                    "diary.source": source,
                    "diary.photos": "0",
                    "diary.transcription": "none",
                    "diary.prompt": "none",
                    "diary.privacy": "private · clasped",
                }
            },
            "tps": [
                {
                    "title": "night",
                    "at": date_str,
                    "grain": "day",
                }
            ],
        }
        meta_yaml["io"]["fields"] = _fields_list(meta_yaml["io"]["fields"])
        (ndir / "meta.yaml").write_text(_yaml_dump(meta_yaml), encoding="utf-8")
        (ndir / "cu-tags.yaml").write_text(_yaml_dump({"tags": [moon["tag"]]}), encoding="utf-8")

        payload = {
            "entry": "",
            "entry_history": [],
            "prompt": None,
            "prompt_history": [],
            "photos": [],
            "updated_at": _now_local().isoformat(),
        }
        (ndir / "clasped" / "payload.dry").write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def _load_payload(self, ndir: Path) -> Dict[str, Any]:
        pp = ndir / "clasped" / "payload.dry"
        if not pp.is_file():
            return {"entry": "", "entry_history": [], "prompt": None, "prompt_history": [], "photos": [], "updated_at": ""}
        return json.loads(pp.read_text(encoding="utf-8"))

    def _save_payload(self, ndir: Path, payload: Dict[str, Any]) -> None:
        (ndir / "clasped").mkdir(parents=True, exist_ok=True)
        payload["updated_at"] = _now_local().isoformat()
        pp = ndir / "clasped" / "payload.dry"
        _atomic_json(pp, payload)

    def _sync_stamps(self, ndir: Path, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Update only exposed stamps in meta.yaml and cu-tags.yaml. Never leak body/prompt text."""
        mp = ndir / "meta.yaml"
        meta = _yaml_load(mp)
        io_f = _fields_dict((meta.get("io") or {}).get("fields"))
        meta.setdefault("io", {})
        date_str = str(io_f.get("diary.date") or ndir.stem)
        moon = moon_for_date(date_str)
        io_f["diary.moon"] = moon["name"]
        io_f["diary.moon_illum"] = moon["illum_label"]

        has_typed = bool((payload.get("entry") or "").strip())
        photos = payload.get("photos") or []
        has_photo = len(photos) > 0
        if has_typed and has_photo:
            io_f["diary.source"] = "typed+paper_photo"
        elif has_photo:
            io_f["diary.source"] = "paper_photo"
        else:
            io_f["diary.source"] = "typed"
        io_f["diary.photos"] = str(len(photos))

        if not has_photo:
            io_f["diary.transcription"] = "none"
        else:
            states = [p.get("transcription_state", "photo_only") for p in photos]
            if "verified" in states:
                io_f["diary.transcription"] = "verified"
            elif "draft" in states:
                io_f["diary.transcription"] = "draft"
            else:
                io_f["diary.transcription"] = "photo_only"

        prompt = payload.get("prompt")
        if prompt and prompt.get("text"):
            if prompt.get("owner_edited") or (prompt.get("by") or "").lower() in ("you", "owner", "kitten", "dani"):
                io_f["diary.prompt"] = "written by you"
            else:
                who = (prompt.get("by") or "Grok")
                who_disp = "Grok" if who.lower() == "grok" else who
                at_disp = prompt.get("at_display") or ""
                io_f["diary.prompt"] = f"written by {who_disp} · {at_disp}".strip(" ·")
        else:
            io_f["diary.prompt"] = "none"

        io_f["diary.privacy"] = "private · clasped"
        # Ensure word_count is never written
        io_f.pop("diary.word_count", None)
        meta["io"]["fields"] = _fields_list(io_f)
        mp.write_text(_yaml_dump(meta), encoding="utf-8")

        # Keep cover file.md clean
        rd = _yaml_load(ndir / "rosedoc.yaml")
        title = rd.get("title") or format_date_title(date_str)
        (ndir / "file.md").write_text(_cover_markdown(title), encoding="utf-8")

        # Neutral stamp tags only
        tp = ndir / "cu-tags.yaml"
        tdata = _yaml_load(tp)
        tags = [t for t in (tdata.get("tags") or []) if not t.startswith("#moon-") and t != "#paper-photo"]
        tags.insert(0, moon["tag"])
        if has_photo:
            tags.append("#paper-photo")
        # Deduplicate preserving order
        seen = set()
        clean_tags = []
        for t in tags:
            if t not in seen:
                seen.add(t)
                clean_tags.append(t)
        tp.write_text(_yaml_dump({"tags": clean_tags}), encoding="utf-8")
        return self._read_stamps_from_dir(ndir)

    def _read_stamps_from_dir(self, ndir: Path) -> Dict[str, Any]:
        rd = _yaml_load(ndir / "rosedoc.yaml")
        meta = _yaml_load(ndir / "meta.yaml")
        tdata = _yaml_load(ndir / "cu-tags.yaml")
        io_f = _fields_dict((meta.get("io") or {}).get("fields"))
        date_str = str(io_f.get("diary.date") or ndir.stem)
        moon = moon_for_date(date_str)
        is_night = re.match(r"^\d{4}-\d{2}-\d{2}$", ndir.stem) is not None
        vol_id = io_f.get("diary.volume") or ndir.parent.name
        stable_id = rd.get("id") or (f"night:{date_str}" if is_night else f"page:{vol_id}:{ndir.stem}")
        return {
            "id": stable_id,
            "doc_key": ndir.stem,
            "title": rd.get("title") or format_date_title(date_str),
            "long_date": format_date_long(date_str),
            "weekday": format_weekday(date_str),
            "crate": rd.get("crate") or "",
            "kind": rd.get("kind") or "diary",
            "path": str(ndir),
            "date": date_str,
            "moon": moon,
            "stamps": {
                "diary.date": date_str,
                "diary.moon": io_f.get("diary.moon") or moon["name"],
                "diary.moon_illum": io_f.get("diary.moon_illum") or moon["illum_label"],
                "diary.volume": vol_id,
                "diary.volume_title": io_f.get("diary.volume_title") or vol_id,
                "diary.era": io_f.get("diary.era") or "",
                "diary.page": str(io_f.get("diary.page") or "1"),
                "diary.source": io_f.get("diary.source") or "typed",
                "diary.photos": str(io_f.get("diary.photos") or "0"),
                "diary.transcription": io_f.get("diary.transcription") or "none",
                "diary.prompt": io_f.get("diary.prompt") or "none",
                "diary.privacy": "private · clasped" if self.is_clasped() else "private · open",
            },
            "tags": tdata.get("tags") or [moon["tag"]],
        }

    def resolve_target(self, target: str, create_if_today: bool = False) -> Path:
        """Resolve night:YYYY-MM-DD, YYYY-MM-DD, today, yesterday, or page:<vol>:<nnn>."""
        t = (target or "today").strip()
        if t in ("today", "tonight"):
            d = today_str()
            return self.ensure_night(d) if create_if_today else self._find_date_or_raise(d, create=True)
        if t == "yesterday":
            d = (_now_local().date() - _dt.timedelta(days=1)).isoformat()
            return self._find_date_or_raise(d, create=create_if_today)
        if t.startswith("night:"):
            d = t[6:].strip()
            _dt.date.fromisoformat(d)
            return self._find_date_or_raise(d, create=create_if_today)
        if re.match(r"^\d{4}-\d{2}-\d{2}$", t):
            _dt.date.fromisoformat(t)
            return self._find_date_or_raise(t, create=create_if_today)
        if t.startswith("page:"):
            parts = t.split(":", 2)
            if len(parts) == 3:
                vol = self.resolve_volume(parts[1])
                ndir = self._night_dir(Path(vol["path"]), parts[2])
                if ndir.is_dir():
                    return ndir
                raise NotFoundError(f"Page not found: {t}")
        # Search by crate id
        for vol in self.list_volumes():
            for d in self._volume_doc_dirs(Path(vol["path"])):
                rd = _yaml_load(d / "rosedoc.yaml")
                if rd.get("crate") == t or rd.get("id") == t:
                    return d
        raise NotFoundError(f"Night or page not found: {target}")

    def _find_date_or_raise(self, date_str: str, create: bool = False) -> Path:
        # Search live volume first, then all volumes
        vols = self.list_volumes()
        for v in reversed(vols):
            ndir = self._night_dir(Path(v["path"]), date_str)
            if ndir.is_dir():
                return ndir
        if create:
            return self.ensure_night(date_str)
        raise NotFoundError(f"No diary night found for {date_str}")

    def list_nights(self, volume: Optional[str] = None, month: Optional[str] = None) -> List[Dict[str, Any]]:
        vols = [self.resolve_volume(volume)] if volume else [self.get_live_volume()]
        items: List[Dict[str, Any]] = []
        for v in vols:
            vdir = Path(v["path"])
            # Ensure tonight exists in the live volume so the rail always has tonight
            if v.get("live"):
                self.ensure_night(today_str(), v["id"])
            for d in self._volume_doc_dirs(vdir):
                st = self._read_stamps_from_dir(d)
                if month and not st["date"].startswith(month):
                    continue
                items.append(st)
        # Oldest -> newest
        items.sort(key=lambda x: (x["date"], x["doc_key"]))
        return items

    def get_stamps(self, target: str) -> Dict[str, Any]:
        ndir = self.resolve_target(target, create_if_today=(target in ("today", "tonight", today_str())))
        return self._read_stamps_from_dir(ndir)

    def search_stamps(self, query: str) -> List[Dict[str, Any]]:
        """Search ONLY exposed stamps, titles, dates, volume titles, and tags. Never touches clasped/."""
        q = (query or "").strip().lower()
        if not q:
            return []
        hits: List[Dict[str, Any]] = []
        for v in self.list_volumes():
            for d in self._volume_doc_dirs(Path(v["path"])):
                st = self._read_stamps_from_dir(d)
                hay = " ".join([
                    st["title"],
                    st["long_date"],
                    st["date"],
                    " ".join(str(val) for val in st["stamps"].values()),
                    " ".join(st["tags"]),
                ]).lower()
                if q in hay:
                    hits.append(st)
        hits.sort(key=lambda x: (x["date"], x["doc_key"]))
        return hits

    def search_full_open(self, query: str) -> List[Dict[str, Any]]:
        """Full-text search allowed ONLY while clasp is open (used by UI rail search)."""
        if self.is_clasped():
            return self.search_stamps(query)
        q = (query or "").strip().lower()
        if not q:
            return []
        hits: List[Dict[str, Any]] = []
        for v in self.list_volumes():
            for d in self._volume_doc_dirs(Path(v["path"])):
                st = self._read_stamps_from_dir(d)
                payload = self._load_payload(d)
                hay = " ".join([
                    st["title"],
                    st["date"],
                    " ".join(str(val) for val in st["stamps"].values()),
                    " ".join(st["tags"]),
                    payload.get("entry") or "",
                    (payload.get("prompt") or {}).get("text") or "",
                    " ".join((p.get("transcription") or "") for p in (payload.get("photos") or [])),
                ]).lower()
                if q in hay:
                    hits.append(st)
        hits.sort(key=lambda x: (x["date"], x["doc_key"]))
        return hits

    def read_night(self, target: str) -> Dict[str, Any]:
        """Return stamps + clasped payload. Refused while clasped."""
        self.require_open()
        ndir = self.resolve_target(target, create_if_today=True)
        st = self._read_stamps_from_dir(ndir)
        payload = self._load_payload(ndir)
        return {
            **st,
            "entry": payload.get("entry") or "",
            "prompt": payload.get("prompt"),
            "prompt_history_count": len(payload.get("prompt_history") or []),
            "photos": payload.get("photos") or [],
            "updated_at": payload.get("updated_at") or "",
            "entry_rev": int(payload.get("entry_rev") or 0),
            "entry_history_count": len(payload.get("entry_history") or []),
        }

    # ---------- Status ----------

    def _content_seq(self) -> str:
        """Opaque change marker for prompt/photo changes, built from payload mtimes and sizes. No private text."""
        parts = []
        try:
            for v in sorted(self.volumes_dir.iterdir()):
                if not v.is_dir():
                    continue
                for d in self._volume_doc_dirs(v):
                    pp = d / "clasped" / "payload.dry"
                    try:
                        stt = pp.stat()
                        parts.append(f"{stt.st_mtime_ns}:{stt.st_size}")
                    except OSError:
                        pass
        except OSError:
            pass
        return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]

    def status(self) -> Dict[str, Any]:
        st = self._load_state()
        t = today_str()
        moon = moon_for_date(t)
        ps = self.prompt_status(t)
        return {
            "clasp": st.get("clasp", "clasped"),
            "editing": bool(st.get("editing", False)),
            "editing_night": st.get("editing_night"),
            "tonight": t,
            "tonight_title": format_date_title(t),
            "moon": f"{moon['name']} {moon['illum_label']}",
            "moon_detail": moon,
            "tonight_has_prompt": ps["exists"],
            "tonight_prompt_by": ps.get("by"),
            "tonight_prompt_at": ps.get("at_display"),
            "active_view": st.get("active_view"),
            "view_seq": st.get("view_seq", 0),
            "toast_seq": int(st.get("toast_seq", 0)),
            "last_toast": st.get("last_toast"),
            "tonight_prompt_rev": ps.get("rev", 0),
            "content_seq": self._content_seq(),
            "auto_lock_minutes": AUTO_LOCK_SECONDS // 60,
        }

    # ---------- Moon Prompt ----------

    def prompt_status(self, date_str: Optional[str] = None) -> Dict[str, Any]:
        """Returns whether a prompt exists, who wrote it, when, rev count. NEVER returns prompt text."""
        d = today_str() if not date_str or date_str in ("today", "tonight") else date_str
        if d.startswith("night:"):
            d = d[6:]
        _dt.date.fromisoformat(d)
        try:
            ndir = self._find_date_or_raise(d, create=False)
        except NotFoundError:
            return {"date": d, "exists": False, "by": None, "at": None, "at_display": None, "rev": 0, "owner_edited": False}
        payload = self._load_payload(ndir)
        pr = payload.get("prompt")
        if not pr or not pr.get("text"):
            return {"date": d, "exists": False, "by": None, "at": None, "at_display": None, "rev": 0, "owner_edited": False}
        return {
            "date": d,
            "exists": True,
            "by": pr.get("by"),
            "at": pr.get("at"),
            "at_display": pr.get("at_display"),
            "rev": int(pr.get("rev") or 1),
            "history_count": len(payload.get("prompt_history") or []),
            "owner_edited": bool(pr.get("owner_edited", False)),
        }

    def prompt_set(
        self,
        text: str,
        date_str: Optional[str] = None,
        source: str = "",
        replace: bool = False,
        by: str = "grok",
        owner_asked: bool = False,
        from_ui: bool = False,
    ) -> Dict[str, Any]:
        """Write Moon prompt into clasped payload without reading body back. Works while clasped!"""
        d = today_str() if not date_str or date_str in ("today", "tonight") else date_str
        if d.startswith("night:"):
            d = d[6:]
        _dt.date.fromisoformat(d)
        clean_text = text.strip()
        if not clean_text:
            raise DiaryError("Prompt text cannot be empty.")

        ndir = self.ensure_night(d)
        payload = self._load_payload(ndir)
        current = payload.get("prompt")

        if current and current.get("text"):
            if current["text"].strip() == clean_text:
                return {
                    "ok": True,
                    "status": "already_there",
                    "night": f"night:{d}",
                    "rev": int(current.get("rev") or 1),
                    "by": current.get("by"),
                    "at": current.get("at"),
                    "at_display": current.get("at_display"),
                }
            if not replace and not from_ui:
                raise PromptExistsError(
                    "tonight already has a prompt; use --replace to keep it in history and write a new one"
                )
            if current.get("owner_edited") and not from_ui and not owner_asked:
                raise OwnerAskedError(
                    "This prompt was written or edited by the owner. Pass --owner-asked only when the owner personally asked to replace it."
                )
            hist = payload.setdefault("prompt_history", [])
            hist.append(current)
            rev = int(current.get("rev") or 1) + 1
            replaced = True
        else:
            rev = 1
            replaced = False

        now = _now_local()
        new_prompt = {
            "text": clean_text,
            "by": "you" if from_ui else (by or "grok"),
            "at": now.strftime("%H:%M"),
            "at_iso": now.isoformat(),
            "at_display": format_time_12h(now),
            "rev": rev,
            "source": source.strip(),
            "owner_edited": bool(from_ui),
        }
        payload["prompt"] = new_prompt
        self._save_payload(ndir, payload)
        self._sync_stamps(ndir, payload)

        if replaced and not from_ui:
            st = self._load_state()
            tseq = int(st.get("toast_seq", 0)) + 1
            st["toast_seq"] = tseq
            st["last_toast"] = {
                "message": "Tonight's prompt was replaced",
                "action": "prompt_undo",
                "date": d,
                "seq": tseq,
                "toast_seq": tseq,
            }
            self._save_state(st)

        return {
            "ok": True,
            "status": "replaced" if replaced else "written",
            "night": f"night:{d}",
            "rev": rev,
            "by": new_prompt["by"],
            "at": new_prompt["at"],
            "at_display": new_prompt["at_display"],
        }

    def prompt_undo(self, date_str: Optional[str] = None) -> Dict[str, Any]:
        d = today_str() if not date_str or date_str in ("today", "tonight") else date_str
        if d.startswith("night:"):
            d = d[6:]
        _dt.date.fromisoformat(d)
        ndir = self._find_date_or_raise(d, create=False)
        payload = self._load_payload(ndir)
        hist = payload.get("prompt_history") or []
        if hist:
            prev = hist.pop()
            payload["prompt"] = prev
            payload["prompt_history"] = hist
            self._save_payload(ndir, payload)
            self._sync_stamps(ndir, payload)
            return {"ok": True, "night": f"night:{d}", "restored_rev": prev.get("rev"), "cleared": False}
        if payload.get("prompt"):
            payload["prompt"] = None
            self._save_payload(ndir, payload)
            self._sync_stamps(ndir, payload)
            return {"ok": True, "night": f"night:{d}", "restored_rev": 0, "cleared": True}
        return {"ok": True, "night": f"night:{d}", "restored_rev": 0, "cleared": False, "status": "nothing_to_undo"}

    # ---------- Entry Writes ----------

    def write_entry(
        self,
        target: str,
        mode: str,
        text: str,
        after: Optional[int] = None,
        by: str = "owner",
        owner_asked: bool = False,
        from_ui: bool = False,
        base_rev: Optional[int] = None,
        resolution: str = "",
        write_id: Optional[str] = None,
        unconfirmed_writes: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        with _ENTRY_LOCK:
            return self._write_entry_locked(target, mode, text, after, by, owner_asked, from_ui, base_rev, resolution,
                                            write_id, unconfirmed_writes)

    def _write_entry_locked(
        self,
        target: str,
        mode: str,
        text: str,
        after: Optional[int],
        by: str,
        owner_asked: bool,
        from_ui: bool,
        base_rev: Optional[int],
        resolution: str,
        write_id: Optional[str] = None,
        unconfirmed_writes: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        self.require_open()
        st = self._load_state()
        ndir = self.resolve_target(target, create_if_today=True)
        night_id = f"night:{ndir.stem}"
        if not from_ui and st.get("editing") and st.get("editing_night") == night_id:
            raise EditingConflictError("Owner is currently typing on this page (EDITING). Wait until they finish.")

        payload = self._load_payload(ndir)
        cur = payload.get("entry") or ""
        cur_rev = int(payload.get("entry_rev") or 0)

        # The previous save from this same window may have reached disk even though
        # its response was lost. Only continue if it is still the latest write.
        own_unconfirmed = bool(
            unconfirmed_writes and payload.get("last_write_id")
            and payload.get("last_write_id") in unconfirmed_writes
        )
        if base_rev is not None and int(base_rev) != cur_rev and text != cur and not own_unconfirmed:
            # Stale save from another window: never overwrite disk. Keep the rejected
            # text in entry_history so both versions stay recoverable.
            hist = payload.setdefault("entry_history", [])
            if not any(h.get("text") == text and h.get("kind") == "conflict" for h in hist):
                hist.append({
                    "text": text,
                    "at": _now_local().isoformat(),
                    "by": by,
                    "kind": "conflict",
                    "base_rev": int(base_rev),
                })
                self._save_payload(ndir, payload)
            err = RevisionConflictError("This page was changed in another window. Nothing was overwritten.")
            err.detail = {
                "conflict": True,
                "id": self._read_stamps_from_dir(ndir)["id"],
                "entry": cur,
                "entry_rev": cur_rev,
                "your_text": text,
            }
            raise err
        if base_rev is not None and int(base_rev) != cur_rev and text == cur:
            return {"ok": True, "id": night_id, "mode": mode, "entry_rev": cur_rev, "unchanged": True,
                    "stamps": self._read_stamps_from_dir(ndir)["stamps"]}

        if mode == "set":
            payload["entry"] = text
        elif mode == "append":
            new_p = text.strip()
            payload["entry"] = (cur.rstrip() + "\n\n" + new_p).strip() if cur.strip() else new_p
        elif mode == "insert":
            paras = [p for p in re.split(r"\n\s*\n", cur.strip()) if p.strip()] if cur.strip() else []
            idx = max(0, min(len(paras), int(after or len(paras))))
            paras.insert(idx, text.strip())
            payload["entry"] = "\n\n".join(paras)
        elif mode == "replace":
            if not from_ui and not owner_asked:
                raise OwnerAskedError("Replacing the whole entry requires --owner-asked when the owner explicitly asked.")
            payload.setdefault("entry_history", []).append({"text": cur, "at": _now_local().isoformat(), "by": by})
            payload["entry"] = text
        else:
            raise DiaryError(f"Unknown write mode: {mode}")

        if payload.get("entry") != cur:
            if mode != "replace":
                payload.setdefault("entry_history", []).append({
                    "text": cur,
                    "at": _now_local().isoformat(),
                    "by": by,
                    "kind": resolution or "edit",
                })
            payload["entry_rev"] = cur_rev + 1
            if write_id:
                payload["last_write_id"] = write_id
            else:
                payload.pop("last_write_id", None)
        self._save_payload(ndir, payload)
        stamps = self._sync_stamps(ndir, payload)
        self.touch_activity()
        return {"ok": True, "id": stamps["id"], "mode": mode, "stamps": stamps["stamps"],
                "entry_rev": int(payload.get("entry_rev") or 0)}

    def entry_history(self, target: str) -> List[Dict[str, Any]]:
        """Earlier versions of the entry, newest last. Refused while clasped."""
        self.require_open()
        ndir = self.resolve_target(target, create_if_today=True)
        payload = self._load_payload(ndir)
        out = []
        for h in payload.get("entry_history") or []:
            out.append({"text": h.get("text") or "", "at": h.get("at") or "", "by": h.get("by") or "",
                        "kind": h.get("kind") or "edit"})
        return out

    # ---------- Photos & Transcription ----------

    def photo_attach(
        self,
        target: str,
        file_path: Optional[str] = None,
        file_bytes: Optional[bytes] = None,
        filename: Optional[str] = None,
        by: str = "owner",
        transcribe: bool = False,
    ) -> Dict[str, Any]:
        self.require_open()
        ndir = self.resolve_target(target, create_if_today=True)
        if file_bytes is None:
            if not file_path:
                raise DiaryError("Provide --file PATH.")
            src = Path(file_path)
            if not src.is_file():
                raise NotFoundError(f"Photo file not found: {file_path}")
            file_bytes = src.read_bytes()
            filename = filename or src.name
        filename = Path(filename or "paper-page.png").name
        digest = hashlib.sha256(file_bytes).hexdigest()

        payload = self._load_payload(ndir)
        photos = payload.setdefault("photos", [])
        for existing in photos:
            if existing.get("sha256") == digest:
                return {"ok": True, "status": "already_there", "photo": existing}

        ext = Path(filename).suffix.lower() or ".png"
        if ext not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"):
            ext = ".png"
        photo_id = f"ph-{uuid.uuid4().hex[:8]}"
        stored_name = f"{photo_id}{ext}"
        pdir = ndir / "clasped" / "photos"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / stored_name).write_bytes(file_bytes)

        now = _now_local()
        rec = {
            "id": photo_id,
            "filename": stored_name,
            "original_name": filename,
            "sha256": digest,
            "attached_at": now.isoformat(),
            "attached_display": now.strftime("%H:%M"),
            "by": by,
            "transcription_state": "draft" if transcribe else "photo_only",
            "transcription": "[Draft transcription ready for your review — click Edit text to refine.]" if transcribe else "",
            "transcription_by": by if transcribe else None,
            "transcription_at": now.isoformat() if transcribe else None,
        }
        photos.append(rec)
        self._save_payload(ndir, payload)
        stamps = self._sync_stamps(ndir, payload)
        self.touch_activity()
        return {"ok": True, "status": "attached", "photo": rec, "stamps": stamps["stamps"]}

    def photo_remove(self, target: str, photo_id: str, owner_asked: bool = False, from_ui: bool = False) -> Dict[str, Any]:
        self.require_open()
        if not from_ui and not owner_asked:
            raise OwnerAskedError("Removing a photo requires --owner-asked when the owner explicitly asked.")
        ndir = self.resolve_target(target)
        payload = self._load_payload(ndir)
        photos = payload.get("photos") or []
        found = None
        kept = []
        for p in photos:
            if p.get("id") == photo_id or p.get("filename") == photo_id:
                found = p
            else:
                kept.append(p)
        if not found:
            raise NotFoundError(f"Photo not found: {photo_id}")
        # Move to recoverable trash
        src = ndir / "clasped" / "photos" / found["filename"]
        if src.is_file():
            stamp = _now_local().strftime("%Y%m%d-%H%M%S")
            with _ENTRY_LOCK:
                dest = self._trashed_photo_dest(self.trash_dir / stamp / ndir.name, found["filename"])
                os.rename(str(src), str(dest))
        payload["photos"] = kept
        self._save_payload(ndir, payload)
        stamps = self._sync_stamps(ndir, payload)
        return {"ok": True, "removed": found["id"], "stamps": stamps["stamps"]}

    def get_photo_path(self, target: str, filename: str) -> Path:
        self.require_open()
        ndir = self.resolve_target(target)
        safe = Path(filename).name
        p = ndir / "clasped" / "photos" / safe
        if not p.is_file():
            raise NotFoundError(f"Photo not found: {safe}")
        return p

    def transcribe_page(
        self,
        target: str,
        text: Optional[str] = None,
        by: str = "grok",
        verify: bool = False,
        from_ui: bool = False,
    ) -> Dict[str, Any]:
        self.require_open()
        ndir = self.resolve_target(target)
        payload = self._load_payload(ndir)
        photos = payload.get("photos") or []
        if not photos:
            raise DiaryError("No paper page photo attached to transcribe.")
        ph = photos[-1]
        if text is not None:
            ph["transcription"] = text
        elif not ph.get("transcription"):
            ph["transcription"] = f"Draft transcription of {ph.get('original_name', 'paper page')} — edit to verify."
        # Only owner in UI may mark verified; CLI always writes draft
        ph["transcription_state"] = "verified" if (verify and from_ui) else "draft"
        ph["transcription_by"] = "you" if from_ui else by
        ph["transcription_at"] = _now_local().isoformat()
        self._save_payload(ndir, payload)
        stamps = self._sync_stamps(ndir, payload)
        self.touch_activity()
        return {"ok": True, "id": stamps["id"], "transcription_state": ph["transcription_state"], "photo": ph}

    def import_volume_page(
        self,
        vol_ref: str,
        page_date: str,
        file_bytes: bytes,
        filename: str,
        transcribe: bool = False,
        transcription_text: str = "",
    ) -> Dict[str, Any]:
        self.require_open()
        vol = self.resolve_volume(vol_ref)
        _dt.date.fromisoformat(page_date)
        vdir = Path(vol["path"])
        existing = self._volume_doc_dirs(vdir)
        page_num = len(existing) + 1
        doc_key = f"{page_num:03d}"
        ndir = self._night_dir(vdir, doc_key)
        while ndir.exists():
            page_num += 1
            doc_key = f"{page_num:03d}"
            ndir = self._night_dir(vdir, doc_key)
        self._create_doc_folder(ndir, vol, date_str=page_date, doc_key=doc_key, page_num=page_num, source="paper_photo")
        target = f"page:{vol['id']}:{doc_key}"
        res = self.photo_attach(target, file_bytes=file_bytes, filename=filename, by="owner", transcribe=transcribe)
        if transcribe and transcription_text.strip():
            self.transcribe_page(target, text=transcription_text.strip(), by="owner", verify=False, from_ui=True)
        return {"ok": True, "page_id": target, "stamps": self._read_stamps_from_dir(ndir), "photo": res.get("photo")}

    def trash_night(self, target: str, owner_asked: bool = False, from_ui: bool = False) -> Dict[str, Any]:
        if not from_ui and not owner_asked:
            raise OwnerAskedError("Trashing a night requires --owner-asked when the owner explicitly asked.")
        ndir = self.resolve_target(target)
        stamp = _now_local().strftime("%Y%m%d-%H%M%S")
        dest = self.trash_dir / stamp / ndir.parent.name / ndir.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(ndir), str(dest))
        return {"ok": True, "trashed": ndir.name, "trash_path": str(dest)}

    # ---------- View commands (Drive -> UI) ----------

    def set_view(self, mode: str, target: Optional[str] = None, volume: Optional[str] = None, by: str = "grok") -> Dict[str, Any]:
        st = self._load_state()
        prev = st.get("active_view")
        seq = int(st.get("view_seq", 0)) + 1
        view = {"mode": mode, "target": target, "volume": volume, "by": by, "prev": prev}
        st["active_view"] = view
        st["view_seq"] = seq
        if mode == "night" and target:
            label = format_date_title(target) if re.match(r"^\d{4}-\d{2}-\d{2}$", target) else target
            st["last_toast"] = {
                "message": f"Grok opened {label}",
                "action": "view_undo",
                "prev": prev,
                "seq": seq,
            }
        elif mode == "today":
            t = today_str()
            view["mode"] = "night"
            view["target"] = t
            view["volume"] = self.get_live_volume()["id"]
            st["last_toast"] = {
                "message": f"Grok opened tonight's page · {format_date_title(t).split(', ', 1)[-1].rsplit(', ', 1)[0]}",
                "action": "view_undo",
                "prev": prev,
                "seq": seq,
            }
        elif mode == "shelf":
            st["last_toast"] = {
                "message": "Grok opened All volumes",
                "action": "view_undo",
                "prev": prev,
                "seq": seq,
            }
        elif mode == "volume" and volume:
            v = self.resolve_volume(volume)
            view["volume"] = v["id"]
            st["last_toast"] = {
                "message": f"Grok opened {v['title']}",
                "action": "view_undo",
                "prev": prev,
                "seq": seq,
            }
        self._save_state(st)
        return {"ok": True, "clasp": st.get("clasp", "clasped"), "view": view, "view_seq": seq}
