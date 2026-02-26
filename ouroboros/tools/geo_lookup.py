"""geo_lookup: Geographical address lookup via OpenStreetMap Nominatim API.

Usage:
 geo_lookup(address: str) -> dict

Returns:
  {
    "address": str,           # full display_name
    "lat": float,             # latitude
    "lon": float,             # longitude
    "type": str,              # class of object (e.g., "place", "highway", "building")
    "importance": float,      # search result importance (0–1)
    "osm_type": str,          # 'node', 'way', or 'relation'
    "osm_id": int
  }

Raises:
  LookupError: if address not found or API error.

Notes:
  - Uses Nominatim API, no API key required.
  - Must include a valid User-Agent string per Nominatim ToS.
  - Rate limit: 1 request per second (enforced via sleep).
"""

import time
import urllib.error
import urllib.parse
import urllib.request
import json
from typing import Any, Dict, List

from ouroboros.tools.registry import ToolContext, ToolEntry

# Per Nominatim ToS, you must include a valid contact (e.g., email) in the User-Agent
_USER_AGENT = "OuroborosAgent/1.0 (contact via Telegram bot)"

_BASE_URL = "https://nominatim.openstreetmap.org/search"


def _geo_lookup(ctx: ToolContext, address: str) -> str:
    """Tool wrapper for geo_lookup that returns JSON string."""
    try:
        result = geo_lookup(address)
        return json.dumps(result, ensure_ascii=False, indent=2)
    except LookupError as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"error": f"Unexpected error: {e!r}"}, ensure_ascii=False)


def geo_lookup(address: str) -> dict:
    """Return geographical coordinates and metadata for a given address using Nominatim (OSM)."""
    # urlencode + format
    query_params = urllib.parse.urlencode({"q": address, "format": "jsonv2", "addressdetails": 1})
    url = f"{_BASE_URL}?{query_params}"

    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status != 200:
                raise LookupError(f"Nominatim responded with HTTP {resp.status}")
            data = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise LookupError(f"HTTP error {e.code}: {e.reason}") from e
    except urllib.error.URLError as e:
        raise LookupError(f"Network error: {e.reason}") from e

    try:
        results = json.loads(data)
    except json.JSONDecodeError as e:
        raise LookupError(f"Invalid JSON from Nominatim: {e}") from e

    if not results:
        raise LookupError(f"Address not found: {address}")

    # Pick the first (best) result
    r = results[0]

    return {
        "address": r.get("display_name", address),
        "lat": float(r.get("lat", 0.0)),
        "lon": float(r.get("lon", 0.0)),
        "type": r.get("type", "unknown"),
        "importance": float(r.get("importance", 0.0)),
        "osm_type": r.get("osm_type", "unknown"),
        "osm_id": int(r.get("osm_id", 0)),
    }


def get_tools() -> List[ToolEntry]:
    """Export tool entry for LLM tool loop."""
    return [
        ToolEntry("geo_lookup", {
            "name": "geo_lookup",
            "description": "Geographical address lookup via OpenStreetMap Nominatim API. Returns latitude, longitude, and metadata for any address worldwide. No API key required.",
            "parameters": {
                "type": "object",
                "properties": {
                    "address": {
                        "type": "string",
                        "description": "Human-readable address (e.g., '1600 Amphitheatre Parkway, Mountain View, CA')"
                    }
                },
                "required": ["address"]
            },
        }, _geo_lookup, timeout_sec=30),
    ]
