"""Launch SeisComP GUI tools (scolv, scrttv) in fully offline mode.

Design principle: NEVER touch the live SeisComP database.
All tools run with:
  --offline          (disables messaging + DB connection)
  --inventory-db     (station metadata from a local SC3ML file)
  --config-db        (empty ConfigModule SC3ML, required because scolv hardcodes
                      LOAD_CONFIGMODULE; without it scolv logs "Failed to load
                      configuration module" and shows an error dialog)
  -i / -I            (event catalog or waveform record stream from local files)
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

# Bundled empty ConfigModule SC3ML — satisfies scolv's LOAD_CONFIGMODULE flag
# without connecting to any database.
_EMPTY_CONFIGDB = Path(__file__).parent.parent / "data" / "empty_configdb.sc3ml.xml"


def _sc_env(seiscomp_root: str) -> dict:
    env = os.environ.copy()
    sc = Path(seiscomp_root)
    env["SEISCOMP_ROOT"] = str(sc)
    env["PATH"] = str(sc / "bin") + ":" + env.get("PATH", "")
    env["LD_LIBRARY_PATH"] = str(sc / "lib") + ":" + env.get("LD_LIBRARY_PATH", "")
    env["PYTHONPATH"] = str(sc / "lib" / "python") + ":" + env.get("PYTHONPATH", "")
    env.setdefault("QT_QPA_PLATFORM", "xcb")
    return env


def _sc3ml_inventory(cfg: dict) -> str:
    """Return a SC3ML inventory path, converting from StationXML if needed."""
    inv = cfg.get("inventory_file", "").strip()
    if not inv or not Path(inv).exists():
        return ""

    sc3ml_path = Path(inv).with_suffix(".sc3ml.xml")

    if sc3ml_path.exists() and sc3ml_path.stat().st_mtime >= Path(inv).stat().st_mtime:
        return str(sc3ml_path)

    try:
        with open(inv) as f:
            head = f.read(512)
        if "geofon.gfz" in head and "seiscomp" in head.lower():
            return inv  # already SC3ML
    except Exception:
        pass

    fdsnxml2inv = str(Path(cfg["seiscomp_root"]) / "bin" / "fdsnxml2inv")
    if not Path(fdsnxml2inv).exists():
        return inv

    try:
        env = _sc_env(cfg["seiscomp_root"])
        r = subprocess.run(
            [fdsnxml2inv, inv, str(sc3ml_path)],
            capture_output=True, text=True, timeout=30, env=env,
        )
        if r.returncode == 0 and sc3ml_path.exists():
            return str(sc3ml_path)
    except Exception:
        pass

    return inv


def launch_scolv(
    cfg: dict,
    event_id: str | None = None,
    input_file: str | None = None,
    extra_args: list[str] | None = None,
) -> subprocess.Popen:
    """Launch scolv in fully offline mode — no live DB interaction.

    Flags used:
      --offline           disables messaging and DB
      --inventory-db      station metadata from local SC3ML file
      --config-db         empty ConfigModule file (prevents "Failed to load
                          configuration module" error from LOAD_CONFIGMODULE flag)
      -I                  record stream from local SDS archive
      -i                  event catalog from local SC3ML file (optional)
      -E                  pre-select event by SeisComP short ID (optional)
    """
    sc_root = cfg["seiscomp_root"]
    scolv_bin = str(Path(sc_root) / "bin" / "scolv")
    record_url = _record_url(cfg)

    cmd = [scolv_bin, "--offline"]

    # Station inventory from local file (required for pick/location display)
    inv = _sc3ml_inventory(cfg)
    if inv:
        cmd += ["--inventory-db", inv]

    # Empty config module — satisfies scolv's LOAD_CONFIGMODULE requirement
    if _EMPTY_CONFIGDB.exists():
        cmd += ["--config-db", str(_EMPTY_CONFIGDB)]

    if record_url:
        cmd += ["-I", record_url]

    if input_file:
        cmd += ["-i", input_file]

    if event_id:
        cmd += ["-E", event_id]

    if extra_args:
        cmd += extra_args

    env = _sc_env(sc_root)
    return subprocess.Popen(cmd, env=env, stderr=subprocess.PIPE)


def launch_scrttv(
    cfg: dict,
    event_time=None,
    window_before: float = 120.0,
    window_after: float = 600.0,
    extra_args: list[str] | None = None,
) -> subprocess.Popen:
    """Launch scrttv in fully offline mode — no live DB interaction."""
    sc_root = cfg["seiscomp_root"]
    scrttv_bin = str(Path(sc_root) / "bin" / "scrttv")

    cmd = [scrttv_bin]

    inv = _sc3ml_inventory(cfg)
    if inv:
        cmd += ["--inventory-db", inv]

    if event_time is not None:
        mseed_file = _extract_event_window(cfg, event_time, window_before, window_after)
        if mseed_file:
            cmd.append(mseed_file)
        else:
            record_url = _record_url(cfg)
            if record_url:
                cmd += ["-I", record_url]
    else:
        record_url = _record_url(cfg)
        if record_url:
            cmd += ["-I", record_url]

    if extra_args:
        cmd += extra_args

    env = _sc_env(sc_root)
    return subprocess.Popen(cmd, env=env, stderr=subprocess.PIPE)


def _extract_event_window(cfg, event_time, before, after):
    """Extract a time window from the SDS archive to a temp MiniSEED file."""
    try:
        from obspy import UTCDateTime, Stream
        from offline_sc.core.archive import ArchiveIndex, get_waveforms

        root = cfg.get("archive_dir", "")
        if not root:
            return None

        t0 = event_time - before
        t1 = event_time + after

        fmt = cfg.get("archive_format", "SDS")
        idx = ArchiveIndex.scan_sds(root) if fmt == "SDS" else ArchiveIndex.scan_flat(root)
        if not idx.channels:
            return None

        st = Stream()
        for ch in idx.channels:
            if ch.channel[-1] not in ("Z", "1", "E"):
                continue
            try:
                part = get_waveforms(cfg, ch, t0, t1)
                st += part
            except Exception:
                pass

        if not st:
            return None

        st.merge(method=1, fill_value=0)
        with tempfile.NamedTemporaryFile(
            suffix=".mseed", delete=False, prefix="offline_sc_scrttv_"
        ) as tf:
            tmp = tf.name
        st.write(tmp, format="MSEED")
        return tmp
    except Exception:
        return None


def write_ep_file(cat_or_xml: object, suffix: str = ".xml") -> str:
    """Write a catalog as SC3ML to a temp file.  Caller cleans up."""
    from obspy import Catalog
    with tempfile.NamedTemporaryFile(
        suffix=suffix, delete=False, prefix="offline_sc_ep_"
    ) as tf:
        tmp = tf.name
    if isinstance(cat_or_xml, Catalog):
        cat_or_xml.write(tmp, format="SC3ML")
    else:
        Path(tmp).write_text(cat_or_xml)
    return tmp


def add_theoretical_picks(event, inv_file: str, max_dist_deg: float = 5.0) -> None:
    """Inject theoretical P/S picks into an ObsPy Event (in-place).

    Reads station positions from the inventory, computes TauP iasp91 travel
    times, and adds one P and one S pick per Z-channel station within
    max_dist_deg.  Picks are marked automatic/preliminary so scolv shows
    them but knows they are not reviewed.

    Does nothing and does not raise if any step fails.
    """
    try:
        from obspy import read_inventory, UTCDateTime
        from obspy.taup import TauPyModel
        from obspy.geodetics import locations2degrees
        from obspy.core.event import Pick, WaveformStreamID, ResourceIdentifier

        org = event.preferred_origin() or (event.origins[0] if event.origins else None)
        if org is None:
            return

        inv = read_inventory(inv_file)
        model = TauPyModel(model="iasp91")
        depth_km = (org.depth or 0) / 1000.0

        event.picks = []  # clear previous (keeps catalog clean)

        for net in inv:
            for sta in net:
                dist_deg = locations2degrees(
                    org.latitude, org.longitude,
                    sta.latitude, sta.longitude,
                )
                if dist_deg > max_dist_deg:
                    continue

                # Prefer HHZ, then BHZ, then any Z channel
                z_chans = sorted(
                    [c for c in sta.channels if c.code.endswith("Z")],
                    key=lambda c: (0 if c.code.startswith("HH") else
                                   1 if c.code.startswith("BH") else 2),
                )
                if not z_chans:
                    continue
                cha = z_chans[0]

                arrivals = model.get_travel_times(
                    depth_km, dist_deg,
                    phase_list=["P", "S", "p", "s", "Pg", "Sg", "Pn", "Sn"],
                )

                seen: set[str] = set()
                for arr in sorted(arrivals, key=lambda a: a.time):
                    phase = "P" if arr.name.upper().startswith("P") else "S"
                    if phase in seen:
                        continue
                    seen.add(phase)
                    pick = Pick(
                        resource_id=ResourceIdentifier(),
                        time=UTCDateTime(org.time) + arr.time,
                        waveform_id=WaveformStreamID(
                            network_code=net.code,
                            station_code=sta.code,
                            location_code=cha.location_code,
                            channel_code=cha.code,
                        ),
                        phase_hint=phase,
                        evaluation_mode="automatic",
                        evaluation_status="preliminary",
                    )
                    event.picks.append(pick)
    except Exception:
        pass  # theoretical picks are optional; never block the launch


def _record_url(cfg: dict) -> str:
    from offline_sc.core.archive import build_record_url
    return cfg.get("record_url") or build_record_url(cfg)


def _is_sc_event_id(event_id: str) -> bool:
    """True if event_id looks like a SeisComP short ID (e.g. '2026jboc')."""
    if not event_id:
        return False
    if event_id.startswith("quakeml:") or event_id.startswith("smi:"):
        return False
    if len(event_id) > 20:
        return False
    return True
