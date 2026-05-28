"""Export reviewed events from a SeisComP database via scxmldump.

Designed to run after scolv commits an event, using _last_modified
timestamps to detect what changed while scolv was open.
"""
from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


# ──────────────────────────────────────────────── DB query ────────────────────

def get_event_ids_modified_since(
    db_url: str,
    since: datetime,
) -> list[str]:
    """Return publicIDs of events whose _last_modified > since.

    since must be a UTC-aware or naive-UTC datetime.
    Uses pymysql directly to avoid requiring a running SeisComP.
    """
    try:
        import pymysql
    except ImportError:
        return []

    host, user, password, database = _parse_mysql_url(db_url)
    if not host:
        return []

    conn = pymysql.connect(
        host=host, user=user, password=password, database=database,
        connect_timeout=5,
    )
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT po.publicID "
            "FROM Event e JOIN PublicObject po ON po._oid = e._oid "
            "WHERE e._last_modified > %s "
            "ORDER BY e._last_modified DESC",
            (since,),
        )
        return [row[0] for row in cur.fetchall()]
    finally:
        conn.close()


def _parse_mysql_url(url: str):
    """Parse mysql://user:pass@host/db → (host, user, password, database)."""
    try:
        rest = url.removeprefix("mysql://")
        userpass, hostdb = rest.split("@", 1)
        user, password = userpass.split(":", 1)
        host, database = hostdb.split("/", 1)
        return host, user, password, database
    except Exception:
        return None, None, None, None


# ──────────────────────────────────────────── scxmldump wrapper ───────────────

def export_events(
    seiscomp_root: str,
    db_url: str,
    event_ids: list[str],
    output_path: str,
    with_picks: bool = True,
    with_amplitudes: bool = True,
    with_magnitudes: bool = True,
) -> tuple[bool, str]:
    """Export specific events from a SC DB to a SC3ML file via scxmldump.

    Returns (success, log_text).
    """
    if not event_ids:
        return False, "No event IDs to export."

    bin_path = str(Path(seiscomp_root) / "bin" / "scxmldump")
    if not Path(bin_path).exists():
        return False, f"scxmldump not found at {bin_path}"

    cmd = [bin_path, "-d", db_url, "-o", output_path]
    for eid in event_ids:
        cmd += ["-E", eid]
    if with_picks:
        cmd.append("-P")
    if with_amplitudes:
        cmd.append("-A")
    if with_magnitudes:
        cmd.append("-M")

    import os
    env = _sc_env(seiscomp_root)
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=60, env=env
        )
        ok = result.returncode == 0
        log = (result.stdout + result.stderr).strip()
        return ok, log or ("OK" if ok else "unknown error")
    except Exception as exc:
        return False, str(exc)


def _sc_env(seiscomp_root: str) -> dict:
    import os
    env = os.environ.copy()
    sc = Path(seiscomp_root)
    env["SEISCOMP_ROOT"] = str(sc)
    env["PATH"] = str(sc / "bin") + ":" + env.get("PATH", "")
    env["LD_LIBRARY_PATH"] = str(sc / "lib") + ":" + env.get("LD_LIBRARY_PATH", "")
    env["PYTHONPATH"] = str(sc / "lib" / "python") + ":" + env.get("PYTHONPATH", "")
    return env


def export_modified_since(
    seiscomp_root: str,
    db_url: str,
    since: datetime,
    output_path: str,
    **kwargs,
) -> tuple[bool, str, list[str]]:
    """Query for recently modified events then export them.

    Returns (success, log, event_ids_exported).
    """
    event_ids = get_event_ids_modified_since(db_url, since)
    if not event_ids:
        return False, "No events modified since scolv was launched.", []

    ok, log = export_events(seiscomp_root, db_url, event_ids, output_path, **kwargs)
    return ok, log, event_ids
