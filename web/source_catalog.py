"""Venue definitions shared with the browser."""

import json
from pathlib import Path

_CATALOG = json.loads(
    (Path(__file__).with_name("static") / "js" / "venue-catalog.json").read_text(encoding="utf-8")
)
VENUES = _CATALOG["venues"]
PACK_VENUES = _CATALOG["packs"]
API_PRESETS = _CATALOG["apiPresets"]
CHINESE_VENUES = tuple(source for source, venue in VENUES.items() if venue.get("language") == "zh")
