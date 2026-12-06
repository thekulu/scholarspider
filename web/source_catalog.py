"""Venue definitions shared with the browser."""

import json
from pathlib import Path

_CATALOG = json.loads(
    (Path(__file__).with_name("static") / "js" / "venue-catalog.json").read_text(encoding="utf-8")
)
VENUES = _CATALOG["venues"]
PACK_VENUES = {**_CATALOG["packs"], "all": list(VENUES)}
API_PRESETS = _CATALOG["apiPresets"]
API_PRESETS["all"] = list(dict.fromkeys(source for preset in API_PRESETS.values() for source in preset))
CHINESE_VENUES = tuple(source for source, venue in VENUES.items() if venue.get("language") == "zh")
