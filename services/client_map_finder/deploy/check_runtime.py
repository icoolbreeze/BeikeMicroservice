"""Check server-local inputs to the public customer-map service."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit


def main() -> int:
    errors = []
    if os.environ.get("CMF_LIVE_CRM_BASE_URL", "").rstrip("/") != "http://127.0.0.1:8020":
        errors.append("Set CMF_LIVE_CRM_BASE_URL to the internal loopback CRM service")
    if not os.environ.get("CMF_LIVE_CRM_INTERNAL_TOKEN", "").strip():
        errors.append("Set CMF_LIVE_CRM_INTERNAL_TOKEN")
    try:
        tiles = urlsplit(os.environ.get("CMF_TILE_URL_TEMPLATE", ""))
        if tiles.scheme != "https" or not tiles.hostname or tiles.username is not None:
            errors.append("Set CMF_TILE_URL_TEMPLATE to the approved HTTPS tile service")
    except ValueError:
        errors.append("Invalid CMF_TILE_URL_TEMPLATE")
    if not os.environ.get("CMF_TILE_ATTRIBUTION", "").strip():
        errors.append("Set CMF_TILE_ATTRIBUTION to the approved provider attribution")
    geo = Path(os.environ.get("CMF_GEO_MASTER_DB_PATH", ""))
    if not geo.is_absolute() or not geo.is_file() or not os.access(geo, os.R_OK):
        errors.append("The spatial database must exist and be readable")
    shares = Path(os.environ.get("CMF_SHARE_DB_PATH", ""))
    if (
        not shares.is_absolute()
        or not shares.parent.is_dir()
        or not os.access(shares.parent, os.W_OK)
        or shares.exists() and not os.access(shares, os.W_OK)
    ):
        errors.append("The shared collections database directory must be writable")

    for error in errors:
        print(error)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
