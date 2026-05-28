"""Scan a working folder to auto-detect catalog, inventory, and archive paths."""
from __future__ import annotations

from pathlib import Path
from typing import Optional


def scan_working_folder(folder: str) -> dict:
    """Return a dict with auto-detected paths found in *folder*.

    Keys returned (value is '' if not found):
      inventory_file  — StationXML or SC3ML
      last_catalog    — QuakeML / SC3ML catalog
      archive_dir     — SDS root or flat MSEED directory
      archive_format  — 'SDS' or 'MSEED_FLAT'
    """
    root = Path(folder)
    if not root.is_dir():
        return {}

    result: dict = {
        "inventory_file": "",
        "last_catalog": "",
        "archive_dir": "",
        "archive_format": "SDS",
    }

    # ── inventory ────────────────────────────────────────────────────
    result["inventory_file"] = _find_inventory(root)

    # ── catalog ──────────────────────────────────────────────────────
    result["last_catalog"] = _find_catalog(root, skip=result["inventory_file"])

    # ── archive ──────────────────────────────────────────────────────
    arc_dir, arc_fmt = _find_archive(root)
    result["archive_dir"] = arc_dir
    result["archive_format"] = arc_fmt

    return result


# ─────────────────────────── helpers ────────────────────────────────

def _find_inventory(root: Path) -> str:
    """Find the most likely StationXML/SC3ML inventory file."""
    xml_files = list(root.glob("*.xml")) + list(root.glob("*.XML"))
    # Also search one directory level deep (e.g. catalog/ subdir)
    xml_files += list(root.glob("*/*.xml")) + list(root.glob("*/*.XML"))

    # Prefer names that suggest station metadata
    priority_keywords = ("inventory", "station", "network", "metadata", "fdsnxml")
    for kw in priority_keywords:
        for f in xml_files:
            if kw in f.name.lower() and _is_inventory_xml(f):
                return str(f)

    # Fall back: any XML that looks like an inventory
    for f in xml_files:
        if _is_inventory_xml(f):
            return str(f)

    return ""


def _is_inventory_xml(path: Path) -> bool:
    try:
        head = path.read_bytes()[:512].decode("utf-8", errors="ignore")
        return (
            "FDSNStationXML" in head
            or "geofon.gfz" in head  # SC3ML
            or "StationXML" in head
        )
    except Exception:
        return False


def _find_catalog(root: Path, skip: str = "") -> str:
    """Find the most likely QuakeML / SC3ML catalog file."""
    candidates = []
    for suffix in ("*.xml", "*.quakeml", "*.qml", "*.XML"):
        candidates += list(root.glob(suffix))
        candidates += list(root.glob(f"*/{suffix}"))

    skip_path = Path(skip) if skip else None
    results: list[tuple[int, Path]] = []  # (priority, path)

    catalog_keywords = ("catalog", "event", "quake", "seism", "hypo", "sc3ml")
    for f in candidates:
        if skip_path and f.resolve() == skip_path.resolve():
            continue
        if not _is_catalog_xml(f):
            continue
        prio = 0
        for kw in catalog_keywords:
            if kw in f.name.lower():
                prio += 1
        results.append((prio, f))

    if not results:
        return ""
    results.sort(key=lambda x: (-x[0], x[1].name))
    return str(results[0][1])


def _is_catalog_xml(path: Path) -> bool:
    try:
        head = path.read_bytes()[:512].decode("utf-8", errors="ignore")
        return (
            "quakeml" in head.lower()
            or "eventParameters" in head
            or "EventParameters" in head
        )
    except Exception:
        return False


def _find_archive(root: Path) -> tuple[str, str]:
    """Detect an SDS archive or flat MSEED directory.

    Returns (archive_dir, format) where format is 'SDS' or 'MSEED_FLAT'.
    """
    # SDS: look for year-like subdirectories (4 digits) that contain NET/STA sub-trees
    year_dirs = [d for d in root.iterdir() if d.is_dir() and d.name.isdigit() and len(d.name) == 4]
    if year_dirs:
        return str(root), "SDS"

    # Also check one level down — sometimes the archive is in a subdirectory
    for child in root.iterdir():
        if not child.is_dir():
            continue
        year_dirs = [d for d in child.iterdir() if d.is_dir() and d.name.isdigit() and len(d.name) == 4]
        if year_dirs:
            return str(child), "SDS"

    # Flat MSEED: look for .mseed / .miniseed files
    mseed_files = list(root.rglob("*.mseed")) + list(root.rglob("*.miniseed"))
    if mseed_files:
        # Use the common ancestor directory
        return str(root), "MSEED_FLAT"

    return "", "SDS"
