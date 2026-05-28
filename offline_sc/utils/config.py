"""Persistent configuration stored in ~/.config/offline_sc/config.json."""
import json
import os
from pathlib import Path

_CONFIG_DIR = Path.home() / ".config" / "offline_sc"
_CONFIG_FILE = _CONFIG_DIR / "config.json"

_DEFAULTS = {
    "working_folder": "",
    "seiscomp_root": str(Path.home() / "seiscomp"),
    "db_url": "mysql://sysop:sysop@localhost/seiscomp",
    "agency_id": "XX",
    "archive_dir": "",
    "archive_format": "SDS",  # SDS or MSEED_FLAT
    "last_catalog": "",
    "inventory_file": "",     # StationXML passed to scolv/scrttv via --inventory-db
    "record_url": "",         # overrides global.cfg recordstream for launched tools
    "reviewed_dir": str(Path.home() / "offline_seiscomp_reviewed"),
    "scolv_extra_args": "",
    "scrttv_extra_args": "",
}


def load() -> dict:
    if _CONFIG_FILE.exists():
        with open(_CONFIG_FILE) as f:
            saved = json.load(f)
        cfg = {**_DEFAULTS, **saved}
    else:
        cfg = dict(_DEFAULTS)
    return cfg


def save(cfg: dict) -> None:
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with open(_CONFIG_FILE, "w") as f:
        json.dump(cfg, f, indent=2)


def seiscomp_bin(cfg: dict, tool: str) -> str:
    return str(Path(cfg["seiscomp_root"]) / "bin" / tool)
