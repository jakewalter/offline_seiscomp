"""QuakeML catalog parsing and SeisComP database integration.

Imports events into SeisComP via `scdispatch` (XML → DB) or directly
writes a SeisComP XML file that scolv can open with --ep.
"""
from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from obspy import read_events, Catalog
from obspy.core.event import Event


@dataclass
class EventSummary:
    event_id: str
    origin_time: str
    origin_epoch: float
    latitude: float
    longitude: float
    depth_km: float
    magnitude: float
    mag_type: str
    agency: str
    description: str
    obspy_event: object  # obspy Event reference

    @classmethod
    def from_obspy(cls, ev: Event) -> "EventSummary":
        oid = ev.resource_id.id if ev.resource_id else "unknown"
        org = ev.preferred_origin() or (ev.origins[0] if ev.origins else None)
        mag = ev.preferred_magnitude() or (ev.magnitudes[0] if ev.magnitudes else None)

        t = str(org.time)[:19] if org else "?"
        epoch = float(org.time.timestamp) if org else 0.0
        lat = round(org.latitude, 4) if org else float("nan")
        lon = round(org.longitude, 4) if org else float("nan")
        dep = round((org.depth or 0) / 1000.0, 2) if org else float("nan")
        mval = round(mag.mag, 2) if mag else float("nan")
        mtype = mag.magnitude_type if mag else "?"
        agency = (
            org.creation_info.agency_id
            if org and org.creation_info
            else "?"
        )
        desc = ""
        for d in ev.event_descriptions:
            if d.type in ("earthquake name", "region name", None):
                desc = d.text
                break

        return cls(
            event_id=oid,
            origin_time=t,
            origin_epoch=epoch,
            latitude=lat,
            longitude=lon,
            depth_km=dep,
            magnitude=mval,
            mag_type=mtype,
            agency=agency,
            description=desc,
            obspy_event=ev,
        )


def load_quakeml(path: str) -> tuple[Catalog, list[EventSummary]]:
    cat = read_events(path)
    summaries = [EventSummary.from_obspy(ev) for ev in cat]
    return cat, summaries


def catalog_to_sc3ml(cat: Catalog, out_path: str) -> None:
    """Write catalog as SeisComP XML (SC3ML) using obspy's converter."""
    cat.write(out_path, format="SC3ML")


def import_to_seiscomp(
    cat: Catalog,
    seiscomp_root: str,
    db_url: str,
    routing: str = "merge",
) -> tuple[bool, str]:
    """Import catalog into SeisComP DB via scdispatch.

    Returns (success, output_log).
    """
    try:
        with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as tf:
            tmp = tf.name
        cat.write(tmp, format="SC3ML")

        scdispatch = str(Path(seiscomp_root) / "bin" / "scdispatch")
        cmd = [
            scdispatch,
            "-i", tmp,
            "-d", db_url,
            "--routingtable", routing,
        ]
        env = _sc_env(seiscomp_root)
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=120, env=env
        )
        Path(tmp).unlink(missing_ok=True)

        ok = result.returncode == 0
        log = result.stdout + result.stderr
        return ok, log
    except Exception as exc:
        return False, str(exc)


def _sc_env(seiscomp_root: str) -> dict:
    import os
    env = os.environ.copy()
    sc = Path(seiscomp_root)
    env["SEISCOMP_ROOT"] = str(sc)
    env["PATH"] = str(sc / "bin") + ":" + env.get("PATH", "")
    env["LD_LIBRARY_PATH"] = str(sc / "lib") + ":" + env.get("LD_LIBRARY_PATH", "")
    pypath = str(sc / "lib" / "python")
    env["PYTHONPATH"] = pypath + ":" + env.get("PYTHONPATH", "")
    return env
