#!/usr/bin/env python3
"""dry.py — Drive it with Grok CLI for roseDIARY (cc.dry).

Read DRIVE.md before driving roseDIARY.
There is intentionally NO unlock command: only the owner opens the clasp in roseDIARY.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "prod"))

from dry_sys.store import (  # noqa: E402
    COVER_PRESETS,
    DiaryError,
    DiaryStore,
    OwnerAskedError,
    today_str,
)


def _out(data: Any, as_json: bool, plain: str) -> int:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print(plain)
    return 0


def _err(msg: str, as_json: bool, code: int = 1) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error": msg, "code": code}, ensure_ascii=False), file=sys.stderr)
    else:
        print(f"error: {msg}", file=sys.stderr)
    return code


def _find_latest_snap() -> str:
    """Find the most recent image in ~/Downloads or ~/Pictures for --latest-snap."""
    exts = {".jpg", ".jpeg", ".png", ".webp"}
    candidates: List[Path] = []
    for base in [Path.home() / "Downloads", Path.home() / "Pictures"]:
        if base.is_dir():
            for p in base.iterdir():
                if p.is_file() and p.suffix.lower() in exts:
                    candidates.append(p)
    if not candidates:
        raise DiaryError("No recent image found in Downloads or Pictures; pass --file PATH.")
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return str(candidates[0])


def _resolve_date_arg(val: str | None) -> str:
    if not val or val in ("today", "tonight"):
        return today_str()
    if val == "yesterday":
        return (_dt.datetime.now().astimezone().date() - _dt.timedelta(days=1)).isoformat()
    if val.startswith("night:"):
        val = val[6:]
    _dt.date.fromisoformat(val)
    return val


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dry.py",
        description="roseDIARY (cc.dry) Drive it with Grok CLI. Stamps are readable while clasped; entry body, photos, transcriptions, and prompt text are withheld while clasped. No unlock command exists.",
    )
    p.add_argument("--store", help="Path to roseDIARY store folder (overrides DRY_STORE)")
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    sub = p.add_subparsers(dest="cmd", required=True)

    # Read commands
    sub.add_parser("status", help="Open page, clasp state, editing flag, tonight's date/moon, and prompt state")
    sub.add_parser("volumes", help="List volumes oldest -> newest (stamps only)")

    p_nights = sub.add_parser("nights", help="List nights in a volume (stamps only)")
    p_nights.add_argument("--volume", help="Volume id or title (default: live volume)")
    p_nights.add_argument("--month", help="Filter by YYYY-MM")

    p_stamps = sub.add_parser("stamps", help="Show exposed stamps of a night or back-catalog page")
    p_stamps.add_argument("target", help="night:YYYY-MM-DD, YYYY-MM-DD, today, yesterday, or page:<vol>:<nnn>")

    p_search = sub.add_parser("search-stamps", help="Search stamps and tags only (never searches clasped/)")
    p_search.add_argument("text", help="Text to match against exposed stamps and tags")

    p_read = sub.add_parser("read", help="Read entry text, prompt text, and transcriptions (refused while clasped)")
    p_read.add_argument("target", help="night:YYYY-MM-DD, YYYY-MM-DD, today, or page:<vol>:<nnn>")

    # Prompt subcommands
    p_prompt = sub.add_parser("prompt", help="Moon prompt commands (status, set, undo)")
    psub = p_prompt.add_subparsers(dest="prompt_cmd", required=True)

    p_ps = psub.add_parser("status", help="Whether a prompt exists, who wrote it, when, rev (never prompt text)")
    p_ps.add_argument("date", nargs="?", default="today", help="YYYY-MM-DD or today (default: today)")

    p_pset = psub.add_parser("set", help="Write Moon prompt for tonight or a date (works while clasped)")
    p_pset.add_argument("date", nargs="?", default="today", help="YYYY-MM-DD or today (default: today)")
    g_pt = p_pset.add_mutually_exclusive_group(required=True)
    g_pt.add_argument("--text", help="Prompt text")
    g_pt.add_argument("--text-file", help="Path to UTF-8 text file containing prompt text")
    p_pset.add_argument("--source", default="", help="Optional source note stored in clasped payload")
    p_pset.add_argument("--replace", action="store_true", help="Replace existing prompt (keeps previous in history)")
    p_pset.add_argument("--by", default="grok", help="Attribution name (default: grok)")
    p_pset.add_argument("--no-focus", action="store_true", help="Do not move the window view")
    p_pset.add_argument("--owner-asked", action="store_true", help="Required when replacing an owner-written prompt")

    p_pundo = psub.add_parser("undo", help="Restore the previous prompt revision (or clear if rev 1)")
    p_pundo.add_argument("date", nargs="?", default="today", help="YYYY-MM-DD or today (default: today)")

    # View subcommands
    p_view = sub.add_parser("view", help="Move the roseDIARY window view (never opens the clasp)")
    vsub = p_view.add_subparsers(dest="view_cmd", required=True)
    vsub.add_parser("today", help="Open tonight's page (stops at closed cover if clasped)")
    p_vn = vsub.add_parser("night", help="Open a night by date")
    p_vn.add_argument("date", help="YYYY-MM-DD, today, or yesterday")
    p_vv = vsub.add_parser("volume", help="Open a volume")
    p_vv.add_argument("volume", help="Volume id or title")
    vsub.add_parser("shelf", help="Open the All volumes shelf scrolled to tonight's live volume")

    # Write commands (refused while clasped)
    p_write = sub.add_parser("write", help="Write to an entry (refused while clasped)")
    p_write.add_argument("target", help="night:YYYY-MM-DD, YYYY-MM-DD, or today")
    g_wr = p_write.add_mutually_exclusive_group(required=True)
    g_wr.add_argument("--append", help="Append a paragraph to the end of the entry")
    g_wr.add_argument("--insert", help="Insert a paragraph after --after PARAGRAPH_NO")
    g_wr.add_argument("--replace", help="Replace the entire entry (requires --owner-asked)")
    p_write.add_argument("--after", type=int, help="1-based paragraph number for --insert")
    p_write.add_argument("--by", default="grok", help="Attribution name")
    p_write.add_argument("--owner-asked", action="store_true", help="Required for --replace")

    # Photo subcommands
    p_photo = sub.add_parser("photo", help="Attach or remove paper-page photos (refused while clasped)")
    phsub = p_photo.add_subparsers(dest="photo_cmd", required=True)
    p_pha = phsub.add_parser("attach", help="Attach a paper-page photo into clasped/photos/")
    p_pha.add_argument("target", help="night:YYYY-MM-DD, YYYY-MM-DD, or today")
    g_ph = p_pha.add_mutually_exclusive_group(required=True)
    g_ph.add_argument("--file", help="Path to photo file")
    g_ph.add_argument("--latest-snap", action="store_true", help="Use most recent photo from Downloads/Pictures")
    p_pha.add_argument("--by", default="grok", help="Attribution name")

    p_phr = phsub.add_parser("remove", help="Move an attached photo to recoverable trash (requires --owner-asked)")
    p_phr.add_argument("target", help="night:YYYY-MM-DD or page:<vol>:<nnn>")
    p_phr.add_argument("photo_id", help="Photo id or filename")
    p_phr.add_argument("--owner-asked", action="store_true", help="Required: owner explicitly asked")

    # Transcribe
    p_tr = sub.add_parser("transcribe", help="Create a draft transcription of an attached paper page (refused while clasped)")
    p_tr.add_argument("target", help="night:YYYY-MM-DD or page:<vol>:<nnn>")
    p_tr.add_argument("--text", help="Draft transcription text")
    p_tr.add_argument("--by", default="grok", help="Attribution name")

    # Lock
    sub.add_parser("lock", help="Close the clasp (safe at any time)")

    # Night trash (owner-asked)
    p_night = sub.add_parser("night", help="Owner-only night actions (trash)")
    nsub = p_night.add_subparsers(dest="night_cmd", required=True)
    p_nt = nsub.add_parser("trash", help="Move a night to recoverable trash (requires --owner-asked)")
    p_nt.add_argument("target", help="night:YYYY-MM-DD or page:<vol>:<nnn>")
    p_nt.add_argument("--owner-asked", action="store_true", help="Required: owner explicitly asked")

    # Volume owner actions
    p_vol = sub.add_parser("volume", help="Owner-only volume actions (new, rename, trash)")
    volsub = p_vol.add_subparsers(dest="vol_cmd", required=True)
    p_vnew = volsub.add_parser("new", help="Create a new back-catalog volume")
    p_vnew.add_argument("title", help="Volume title")
    p_vnew.add_argument("--era", default="", help="Era label")
    p_vnew.add_argument("--from", dest="date_from", default="", help="Start year/date")
    p_vnew.add_argument("--to", dest="date_to", default="", help="End year/date")
    p_vnew.add_argument("--cover", default="sage-linen", choices=list(COVER_PRESETS.keys()), help="Cover preset")

    p_vren = volsub.add_parser("rename", help="Rename a volume")
    p_vren.add_argument("volume", help="Volume id or title")
    p_vren.add_argument("--title", required=True, help="New volume title")

    p_vtr = volsub.add_parser("trash", help="Move a volume to recoverable trash (requires --owner-asked)")
    p_vtr.add_argument("volume", help="Volume id or title")
    p_vtr.add_argument("--owner-asked", action="store_true", help="Required: owner explicitly asked")

    return p


def main(argv: List[str] | None = None) -> int:
    # Allow --json anywhere on the command line for ergonomic CLI usage
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    as_json_flag = False
    cleaned: List[str] = []
    for tok in raw_argv:
        if tok == "--json":
            as_json_flag = True
        else:
            cleaned.append(tok)

    parser = build_parser()
    args = parser.parse_args(cleaned)
    as_json = bool(args.as_json or as_json_flag)

    try:
        store = DiaryStore(args.store)

        if args.cmd == "status":
            st = store.status()
            plain = (
                f"clasp: {st['clasp']}\n"
                f"editing: {'EDITING' if st['editing'] else 'no'}\n"
                f"tonight: {st['tonight']} ({st['moon']})\n"
                f"prompt: {'yes (' + str(st['tonight_prompt_by']) + ' · ' + str(st['tonight_prompt_at']) + ')' if st['tonight_has_prompt'] else 'none'}"
            )
            return _out(st, as_json, plain)

        if args.cmd == "volumes":
            vols = store.list_volumes()
            lines = [
                f"{v['id']} | {v['title']} | {v.get('era','')} | {v.get('from','')}–{v.get('to','')} | {v['pages']} pages | {v['source']}{' | LIVE' if v.get('live') else ''}"
                for v in vols
            ]
            return _out({"volumes": vols}, as_json, "\n".join(lines) if lines else "(no volumes)")

        if args.cmd == "nights":
            items = store.list_nights(volume=args.volume, month=args.month)
            lines = [
                f"{n['id']} | {n['title']} | {n['stamps']['diary.moon']} {n['stamps']['diary.moon_illum']} | {n['stamps']['diary.source']} | photos:{n['stamps']['diary.photos']} | prompt:{n['stamps']['diary.prompt']}"
                for n in items
            ]
            return _out({"nights": items}, as_json, "\n".join(lines) if lines else "(no nights)")

        if args.cmd == "stamps":
            st = store.get_stamps(args.target)
            lines = [f"{st['id']} · {st['title']}"] + [f"  {k}: {v}" for k, v in st["stamps"].items()] + [f"  tags: {' '.join(st['tags'])}"]
            return _out(st, as_json, "\n".join(lines))

        if args.cmd == "search-stamps":
            hits = store.search_stamps(args.text)
            lines = [f"{h['id']} | {h['title']} | {h['stamps']['diary.moon']} | {' '.join(h['tags'])}" for h in hits]
            return _out({"query": args.text, "hits": hits}, as_json, "\n".join(lines) if lines else "(no stamp matches)")

        if args.cmd == "read":
            data = store.read_night(args.target)
            prompt_str = f"Prompt ({data['prompt']['by']} · {data['prompt']['at_display']}): {data['prompt']['text']}\n\n" if data.get("prompt") else ""
            plain = f"{data['id']} · {data['title']}\n{prompt_str}{data['entry'] or '(empty entry)'}"
            for ph in data.get("photos") or []:
                tr = (ph.get("transcription") or "").strip()
                state_tr = ph.get("transcription_state") or "photo_only"
                if tr:
                    plain += f"\n\nTranscription ({ph.get('id')}, {state_tr}):\n{tr}"
                else:
                    plain += f"\n\nPhoto {ph.get('id')}: no transcription ({state_tr})"
            return _out(data, as_json, plain)

        if args.cmd == "prompt":
            if args.prompt_cmd == "status":
                d = _resolve_date_arg(args.date)
                ps = store.prompt_status(d)
                plain = (
                    f"{ps['date']}: written by {ps['by']} · {ps['at_display']} (rev {ps['rev']})"
                    if ps["exists"]
                    else f"{ps['date']}: no prompt"
                )
                return _out(ps, as_json, plain)

            if args.prompt_cmd == "set":
                d = _resolve_date_arg(args.date)
                if args.text_file:
                    text = Path(args.text_file).read_text(encoding="utf-8")
                else:
                    text = args.text
                res = store.prompt_set(
                    text=text,
                    date_str=d,
                    source=args.source,
                    replace=args.replace,
                    by=args.by,
                    owner_asked=args.owner_asked,
                )
                if res["status"] == "already_there":
                    return _out(res, as_json, f"already there ({res['night']} rev {res['rev']})")
                return _out(
                    res,
                    as_json,
                    f"roseDIARY> {res['night']}\nprompt> written by {res['by']} · {res['at']} · rev {res['rev']}",
                )

            if args.prompt_cmd == "undo":
                d = _resolve_date_arg(args.date)
                res = store.prompt_undo(d)
                if res.get("cleared"):
                    plain = f"cleared prompt on {res['night']}"
                elif res.get("status") == "nothing_to_undo":
                    plain = f"nothing to undo on {res['night']}"
                else:
                    plain = f"restored rev {res['restored_rev']} on {res['night']}"
                return _out(res, as_json, plain)

        if args.cmd == "view":
            if args.view_cmd == "today":
                res = store.set_view("today")
                clasp_note = "clasp closed · waiting for the owner to unlatch" if res["clasp"] != "open" else "open"
                return _out(res, as_json, f"opened tonight's page · {clasp_note}")
            if args.view_cmd == "night":
                d = _resolve_date_arg(args.date)
                res = store.set_view("night", target=d)
                clasp_note = "clasp closed · waiting for the owner to unlatch" if res["clasp"] != "open" else "open"
                return _out(res, as_json, f"opened night:{d} · {clasp_note}")
            if args.view_cmd == "volume":
                res = store.set_view("volume", volume=args.volume)
                return _out(res, as_json, f"opened volume {res['view']['volume']}")
            if args.view_cmd == "shelf":
                res = store.set_view("shelf")
                return _out(res, as_json, "opened All volumes shelf (scrolled to live volume)")

        if args.cmd == "write":
            if args.append is not None:
                res = store.write_entry(args.target, "append", args.append, by=args.by)
            elif args.insert is not None:
                res = store.write_entry(args.target, "insert", args.insert, after=args.after, by=args.by)
            else:
                res = store.write_entry(args.target, "replace", args.replace, by=args.by, owner_asked=args.owner_asked)
            return _out(res, as_json, f"updated {res['id']} ({res['mode']})")

        if args.cmd == "photo":
            if args.photo_cmd == "attach":
                fpath = _find_latest_snap() if args.latest_snap else args.file
                res = store.photo_attach(args.target, file_path=fpath, by=args.by)
                if res["status"] == "already_there":
                    return _out(res, as_json, f"already there ({res['photo']['id']})")
                return _out(res, as_json, f"attached {res['photo']['filename']} ({res['photo']['id']})")
            if args.photo_cmd == "remove":
                res = store.photo_remove(args.target, args.photo_id, owner_asked=args.owner_asked)
                return _out(res, as_json, f"moved photo {res['removed']} to trash")

        if args.cmd == "transcribe":
            res = store.transcribe_page(args.target, text=args.text, by=args.by, verify=False, from_ui=False)
            return _out(res, as_json, f"draft transcription saved for {res['id']} (state: {res['transcription_state']})")

        if args.cmd == "lock":
            changed, _ = store.lock_clasp()
            res = {"ok": True, "clasp": "clasped", "already_clasped": not changed}
            return _out(res, as_json, "clasp closed" if changed else "already clasped")

        if args.cmd == "night":
            if args.night_cmd == "trash":
                res = store.trash_night(args.target, owner_asked=args.owner_asked)
                return _out(res, as_json, f"moved {res['trashed']} to recoverable trash")

        if args.cmd == "volume":
            if args.vol_cmd == "new":
                vol = store.create_volume(args.title, era=args.era, date_from=args.date_from, date_to=args.date_to, cover=args.cover)
                return _out({"ok": True, "volume": vol}, as_json, f"created volume {vol['id']} ({vol['title']})")
            if args.vol_cmd == "rename":
                vol = store.rename_volume(args.volume, args.title)
                return _out({"ok": True, "volume": vol}, as_json, f"renamed volume {vol['id']} -> {vol['title']}")
            if args.vol_cmd == "trash":
                if not args.owner_asked:
                    raise OwnerAskedError("Trashing a volume requires --owner-asked when the owner explicitly asked.")
                res = store.trash_volume(args.volume)
                return _out({"ok": True, **res}, as_json, f"moved volume {res['trashed']} to recoverable trash")

        return _err("Unknown command", as_json, 1)
    except DiaryError as e:
        return _err(str(e), as_json, e.exit_code)
    except ValueError as e:
        return _err(f"Invalid value: {e}", as_json, 1)


if __name__ == "__main__":
    raise SystemExit(main())
