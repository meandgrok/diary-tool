"""Local deterministic astronomical moon phase calculator for roseDIARY."""
from __future__ import annotations

import datetime as _dt
import math
from typing import Dict, Any

# Synodic month length in days
SYNODIC_MONTH = 29.530588853
# Reference New Moon: 2000-01-06 18:14 UTC (JD 2451550.259722)
REF_NEW_MOON_UTC = _dt.datetime(2000, 1, 6, 18, 14, 0, tzinfo=_dt.timezone.utc)


def moon_for_date(date_str: str) -> Dict[str, Any]:
    """Return moon phase info for YYYY-MM-DD (evening local ~21:00 EST / 02:00 UTC next day)."""
    y, m, d = (int(x) for x in date_str.split("-"))
    # Evening in America/New_York (~21:00 UTC-5 => next day 02:00 UTC)
    target = _dt.datetime(y, m, d, 21, 0, 0, tzinfo=_dt.timezone(_dt.timedelta(hours=-5)))
    target_utc = target.astimezone(_dt.timezone.utc)
    days = (target_utc - REF_NEW_MOON_UTC).total_seconds() / 86400.0
    age = days % SYNODIC_MONTH
    frac = age / SYNODIC_MONTH  # 0 = new, 0.5 = full, 1 = new
    illum = round(((1.0 - math.cos(2.0 * math.pi * frac)) / 2.0) * 100)

    if frac < 0.03 or frac >= 0.97:
        name = "New Moon"
        short = "New"
        tag = "#moon-new"
    elif frac < 0.22:
        name = "Waxing Crescent"
        short = "Waxing"
        tag = "#moon-waxing"
    elif frac < 0.28:
        name = "First Quarter"
        short = "Quarter"
        tag = "#moon-first-quarter"
    elif frac < 0.47:
        name = "Waxing Gibbous"
        short = "Waxing"
        tag = "#moon-waxing"
    elif frac < 0.53:
        name = "Full Moon"
        short = "Full"
        tag = "#moon-full"
    elif frac < 0.72:
        name = "Waning Gibbous"
        short = "Waning"
        tag = "#moon-waning"
    elif frac < 0.78:
        name = "Last Quarter"
        short = "Quarter"
        tag = "#moon-last-quarter"
    else:
        name = "Waning Crescent"
        short = "Waning"
        tag = "#moon-waning"

    return {
        "date": date_str,
        "name": name,
        "short": short,
        "illum": int(illum),
        "illum_label": f"{int(illum)}%",
        "frac": round(frac, 4),
        "age_days": round(age, 2),
        "tag": tag,
        "label": f"{name} · {int(illum)}% illuminated",
        "aria": f"{name}, {int(illum)}% illuminated",
    }
