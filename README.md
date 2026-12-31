<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/banner/rosediary-banner-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/banner/rosediary-banner-light.png">
  <img alt="roseDIARY: A quiet place to write down the day." src="docs/banner/rosediary-banner-light.png" width="100%">
</picture>

# roseDIARY

![Drive it with Grok!](https://img.shields.io/badge/%E2%9C%A6-Drive%20it%20with%20Grok%21-6d28d9?style=for-the-badge&labelColor=b45309)

A private nightly diary and multi-era paper journal shelf for **Rosewood OS**.

A Pocket ROM by CC (SKU `cc.dry`), shared as part of [me & grok](https://github.com/meandgrok).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/rosediary-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/rosediary-light.png">
  <img alt="roseDIARY showing the December 28 diary entry with a moon prompt and an illustrated cottage, beside a list of earlier nights." src="docs/screenshots/rosediary-light.png" width="100%">
</picture>

## What it is

- **Midnight Folio & Daylight Vellum:** a bound folio inside the Rosewood window in Orbital Obsidian (dark) and Solar Alabaster (light), with subtle Rose Linen dirty-watercolor margin washes.
- **Clasp privacy:** opens clasped on every launch and re-clasps after 10 minutes idle. Every night is a `.rosedoc`, and cabinet tools (`sideCAB`, `datBOX`, `fileCAB`) see **only the stamps** (date, moon phase, volume, source, photo count, prompt state) — even while the clasp is open. Entry text, prompt text, photos, and transcriptions live exclusively inside `clasped/`.
- **The clasp is not encryption.** It hides private writing inside Rosewood's cabinet tools and the roseDIARY window. The files in `clasped/` are plain text and images on disk, so anyone or any program that can open files on this computer can read them.
- **Local programs:** roseDIARY refuses browser writes that carry a foreign Origin or a non-local Host, but a local program can still send those headers itself and fake the clasp header to open the clasp.
- **Backup before conversion:** before roseDIARY converts an existing diary's stamps, it saves the original `meta.yaml` and `rosedoc.yaml` files in the diary store at `.diary-conversion-backup/backup.rosedoc/clasped/`. The backup keeps the original file bytes, including YAML comments, and later conversions do not overwrite files already backed up. Its hidden folder is not shown as diary nights, and fileCAB refuses to read inside it. To restore a file, copy it back to the matching night in `volumes/`; each `<night>.night-backup` folder corresponds to `<night>.rosedoc`.
- **Nightly Moon prompt:** your agent writes tonight's Moon prompt shaped by your day through Drive it with Grok (`dry.py prompt set`), showing **Written by Grok · time** with history and Undo.
- **Paper pages & All Volumes shelf:** tip in photos of handwritten notebook pages inline (Photo only or Draft transcription), and keep past physical journals as volumes on one shelf running oldest to newest, opening scrolled to tonight.

## Drive it with Grok!

roseDIARY ships a full Drive it with Grok CLI (`dry.py`) and manual. Read [DRIVE.md](DRIVE.md) before driving it. There is intentionally no unlock command — only the owner opens the clasp inside the roseDIARY window.

## Running standalone

```bash
python3 run-standalone.py
```

Or set `DRY_PORT` / `DRY_STORE` to customize the port (default `43196`) and store folder.
