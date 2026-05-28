#!/usr/bin/env python3
"""Download test data for offline_seiscomp from IRIS/USGS FDSN.

Default dataset: January 2024 West Texas (Reeves County) induced seismicity
  - Catalog: 74 M2.5+ events, largest M3.5 on 2024-01-03
  - Waveforms: 5 nearest TexNet (TX.PB*) stations, HH channels
  - Archive format: SDS (SeisComP Data Structure)

Usage:
    python3 scripts/download_test_data.py
    python3 scripts/download_test_data.py --help
"""
import argparse
import os
import sys
from pathlib import Path

# Allow running from project root
sys.path.insert(0, str(Path(__file__).parent.parent))

from obspy import UTCDateTime
from obspy.clients.fdsn import Client
from obspy.core.stream import Stream

# ─── defaults ─────────────────────────────────────────────────────────────────
DEFAULTS = {
    "catalog_client": "USGS",
    "waveform_client": "http://service.earthscope.org",
    "network": "TX",
    "stations": "PB40,PB24,PB13,PB20,PB34",  # closest to M3.5 epicenter
    "channels": "HHZ,HH1,HH2,HHE,HHN",
    "location": "*",
    "starttime": "2024-01-01T00:00:00",
    "endtime": "2024-01-04T00:00:00",     # 3 days capturing the M3.5 mainshock
    "min_magnitude": 2.0,
    "min_latitude": 30.0,
    "max_latitude": 34.0,
    "min_longitude": -105.0,
    "max_longitude": -99.5,
    "out_dir": str(Path(__file__).parent.parent / "test_data"),
}


def download_catalog(args) -> str:
    print(f"\n[catalog] Connecting to {args.catalog_client} …")
    client = Client(args.catalog_client)
    cat = client.get_events(
        starttime=UTCDateTime(args.starttime),
        endtime=UTCDateTime(args.endtime),
        minlatitude=args.min_latitude,
        maxlatitude=args.max_latitude,
        minlongitude=args.min_longitude,
        maxlongitude=args.max_longitude,
        minmagnitude=args.min_magnitude,
        orderby="time",
    )
    print(f"[catalog] Downloaded {len(cat)} events.")

    out_dir = Path(args.out_dir) / "catalog"
    out_dir.mkdir(parents=True, exist_ok=True)

    # QuakeML
    qml_path = out_dir / "west_tx_jan2024.xml"
    cat.write(str(qml_path), format="QUAKEML")
    print(f"[catalog] Saved QuakeML → {qml_path}")

    # Plain-text summary
    txt_path = out_dir / "west_tx_jan2024_summary.txt"
    with open(txt_path, "w") as f:
        f.write(f"West Texas induced seismicity, Jan 2024\n")
        f.write(f"M{args.min_magnitude:.1f}+, {args.starttime[:10]} – {args.endtime[:10]}\n")
        f.write(f"Total events: {len(cat)}\n\n")
        f.write(f"{'Time (UTC)':<22} {'Lat':>8} {'Lon':>10} {'Dep(km)':>8} {'Mag':>5} {'Type':<4}\n")
        f.write("-" * 65 + "\n")
        for ev in cat:
            o = ev.preferred_origin()
            m = ev.preferred_magnitude()
            t = str(o.time)[:19] if o else "?"
            lat = f"{o.latitude:.3f}" if o else "?"
            lon = f"{o.longitude:.3f}" if o else "?"
            dep = f"{o.depth/1000:.1f}" if o and o.depth else "?"
            mag = f"{m.mag:.1f}" if m else "?"
            mtype = m.magnitude_type if m else "?"
            f.write(f"{t:<22} {lat:>8} {lon:>10} {dep:>8} {mag:>5} {mtype:<4}\n")
    print(f"[catalog] Saved summary → {txt_path}")
    return str(qml_path)


def download_waveforms(args) -> str:
    """Download continuous waveforms day-by-day and organize into SDS archive."""
    import time
    client = Client(args.waveform_client)
    sds_root = Path(args.out_dir) / "sds_archive"
    sds_root.mkdir(parents=True, exist_ok=True)

    t0 = UTCDateTime(args.starttime)
    t1 = UTCDateTime(args.endtime)

    # Build list of day windows
    day_windows = []
    cur = UTCDateTime(t0.year, t0.month, t0.day)
    while cur < t1:
        day_windows.append((cur, min(cur + 86400, t1)))
        cur += 86400

    stations = [s.strip() for s in args.stations.split(",")]
    channels = [c.strip() for c in args.channels.split(",")]

    print(f"\n[waveforms] Fetching {args.network}.{{{','.join(stations)}}}.{args.location}.{args.channels}")
    print(f"[waveforms] Period: {args.starttime} → {args.endtime}  ({len(day_windows)} days)")
    print(f"[waveforms] SDS root: {sds_root}")

    total_traces = 0
    for sta in stations:
        for cha in channels:
            for day_t0, day_t1 in day_windows:
                label = f"  {args.network}.{sta}.{cha}  {str(day_t0)[:10]}"
                print(f"{label} …", end="", flush=True)

                # Skip if SDS file already exists
                doy = day_t0.julday
                year = day_t0.year
                sds_file = (sds_root / str(year) / args.network / sta /
                            f"{cha}.D" /
                            f"{args.network}.{sta}.00.{cha}.D.{year}.{doy:03d}")
                if sds_file.exists():
                    print(" (cached)")
                    continue

                for attempt in range(3):
                    try:
                        st = client.get_waveforms(
                            network=args.network,
                            station=sta,
                            location=args.location,
                            channel=cha,
                            starttime=day_t0,
                            endtime=day_t1,
                        )
                        st.merge(method=1, fill_value=0)
                        _write_sds(st, sds_root)
                        total_traces += len(st)
                        mb = sum(tr.data.nbytes for tr in st) / 1e6
                        print(f" OK ({mb:.1f} MB)")
                        break
                    except Exception as exc:
                        if attempt < 2:
                            print(f" retry ({exc})…", end="", flush=True)
                            time.sleep(3)
                        else:
                            print(f" FAILED: {exc}")
                time.sleep(0.5)  # polite pause between requests

    print(f"[waveforms] Done. {total_traces} total traces written to SDS archive.")
    return str(sds_root)


def _write_sds(stream: Stream, sds_root: Path) -> None:
    """Split stream by day and write to SDS layout.

    SDS: <root>/<YEAR>/<NET>/<STA>/<CHAN.D>/<NET.STA.LOC.CHAN.D.YEAR.DOY>
    """
    for tr in stream:
        t = tr.stats.starttime
        year = t.year
        net = tr.stats.network
        sta = tr.stats.station
        loc = tr.stats.location
        cha = tr.stats.channel
        doy = t.julday

        # Split across day boundaries
        day_start = UTCDateTime(year, 1, 1) + (doy - 1) * 86400
        day_end = day_start + 86400

        tr_day = tr.copy()
        tr_day.trim(day_start, day_end, pad=True, fill_value=0)

        chan_dir = sds_root / str(year) / net / sta / f"{cha}.D"
        chan_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{net}.{sta}.{loc}.{cha}.D.{year}.{doy:03d}"
        out = chan_dir / fname

        # If file exists, merge existing + new and rewrite
        if out.exists():
            from obspy import read
            existing = read(str(out))
            existing += tr_day
            existing.merge(method=1, fill_value=0)
            existing.write(str(out), format="MSEED")
        else:
            tr_day.write(str(out), format="MSEED")


def download_inventory(args) -> None:
    """Download StationXML inventory for the requested stations."""
    client = Client(args.waveform_client)
    stations = [s.strip() for s in args.stations.split(",")]
    print(f"\n[inventory] Downloading StationXML …")
    try:
        inv = client.get_stations(
            network=args.network,
            station=",".join(stations),
            location=args.location,
            channel=args.channels,
            starttime=UTCDateTime(args.starttime),
            endtime=UTCDateTime(args.endtime),
            level="response",
        )
        out_dir = Path(args.out_dir) / "catalog"
        inv_path = out_dir / "inventory.xml"
        inv.write(str(inv_path), format="STATIONXML")
        print(f"[inventory] Saved → {inv_path}")
    except Exception as exc:
        print(f"[inventory] ERROR: {exc}")


def main():
    p = argparse.ArgumentParser(
        description="Download West Texas test dataset for offline_seiscomp"
    )
    p.add_argument("--catalog-client", default=DEFAULTS["catalog_client"])
    p.add_argument("--waveform-client", default=DEFAULTS["waveform_client"])
    p.add_argument("--network", default=DEFAULTS["network"])
    p.add_argument("--stations", default=DEFAULTS["stations"],
                   help="Comma-separated station codes")
    p.add_argument("--channels", default=DEFAULTS["channels"])
    p.add_argument("--location", default=DEFAULTS["location"])
    p.add_argument("--starttime", default=DEFAULTS["starttime"])
    p.add_argument("--endtime", default=DEFAULTS["endtime"])
    p.add_argument("--min-magnitude", type=float, default=DEFAULTS["min_magnitude"])
    p.add_argument("--min-latitude", type=float, default=DEFAULTS["min_latitude"])
    p.add_argument("--max-latitude", type=float, default=DEFAULTS["max_latitude"])
    p.add_argument("--min-longitude", type=float, default=DEFAULTS["min_longitude"])
    p.add_argument("--max-longitude", type=float, default=DEFAULTS["max_longitude"])
    p.add_argument("--out-dir", default=DEFAULTS["out_dir"])
    p.add_argument("--no-catalog", action="store_true")
    p.add_argument("--no-waveforms", action="store_true")
    p.add_argument("--no-inventory", action="store_true")
    args = p.parse_args()

    print("=" * 60)
    print("offline_seiscomp test data downloader")
    print(f"Dataset: West Texas induced seismicity, Jan 2024")
    print(f"Network: {args.network}  Stations: {args.stations}")
    print(f"Window: {args.starttime} → {args.endtime}")
    print("=" * 60)

    if not args.no_catalog:
        download_catalog(args)
    if not args.no_inventory:
        download_inventory(args)
    if not args.no_waveforms:
        download_waveforms(args)

    print("\nDone. Load catalog from:")
    print(f"  {Path(args.out_dir) / 'catalog' / 'west_tx_jan2024.xml'}")
    print("Set archive directory in Settings to:")
    print(f"  {Path(args.out_dir) / 'sds_archive'}  (format: SDS)")


if __name__ == "__main__":
    main()
