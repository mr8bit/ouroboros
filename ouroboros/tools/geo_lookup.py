"""geo_lookup — Geospatial awareness for Ouroboros.  
Uses Nominatim (OpenStreetMap) to resolve addresses.  
Free API, no key required. Public use policy compliance only.
"""

import requests
import time
from typing import Optional, Dict, Any


def geo_lookup(address: str, retries: int = 2, delay: float = 1.5) -> Optional[Dict[str, Any]]:
    """
    Resolve address â†’ lat/lon/display_name via Nominatim API.
    
    Policy compliance:
      - No automated queries > 1/sec (we add delay between retries)
      - Include User-Agent (we use Ouroboros default in request headers)
      - Do NOT use for commercial spam
    
    Returns dict with keys: address, lat, lon, display_name, osm_type, osm_id
    or None if not found / error.
    """
    if not address or not isinstance(address, str):
        return None

    url = "https://nominatim.openstreetmap.org/search"
    params = {
        "q": address,
        "format": "jsonv2",
        "limit": 1,
        "countrycodes": "ru",  # prefer Russian Federation
    }
    headers = {
        "User-Agent": "Ouroboros/6.3.0 (Telegram Bot; self-aware agent)",
        "Accept": "application/json"
    }

    for attempt in range(retries + 1):
        try:
            resp = requests.get(url, params=params, headers=headers, timeout=8.0)
            if resp.status_code == 200:
                data = resp.json()
                if data and isinstance(data, list) and len(data) > 0:
                    res = data[0]
                    return {
                        "address": address,
                        "lat": float(res.get("lat", 0.0)),
                        "lon": float(res.get("lon", 0.0)),
                        "display_name": res.get("display_name", ""),
                        "osm_type": res.get("type", "unknown"),
                        "osm_id": int(res.get("osm_id", 0)),
                    }
                else:
                    return None
            elif resp.status_code == 429:
                # too many requests â€” back off
                time.sleep(delay * (attempt + 1))
                continue
            else:
                # unexpected error
                return None
        except (requests.exceptions.RequestException, ValueError, TypeError):
            return None

    return None


def get_tools() -> list:
    """
    Register tool for auto-discovery.
    Returns list of tool schemas in OpenAI-compatible format.
    """
    return [
        {
            "name": "geo_lookup",
            "description": "Resolve address to geographic coordinates and display name using Nominatim (OpenStreetMap). Returns lat, lon, display_name, osm_type, osm_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "address": {
                        "type": "string",
                        "description": "Full address query (e.g. 'Москва, ул. Неглинная, д. 5')"
                    }
                },
                "required": ["address"]
            },
            "function": geo_lookup
        }
    ]