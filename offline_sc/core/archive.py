"""Waveform archive access (SDS or flat-MSEED) with efficient overview loading.

SDS layout: <root>/<YEAR>/<NET>/<STA>/<CHAN.D>/<NET.STA.LOC.CHAN.D.YEAR.DOY>
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import numpy as np
from obspy import Stream, UTCDateTime, read
from obspy.clients.filesystem.sds import Client as SDSClient


@dataclass
class ChannelInfo:
    network: str
    station: str
    location: str
    channel: str
    start: UTCDateTime
    end: UTCDateTime
    nfiles: int = 0

    @property
    def seed_id(self) -> str:
        return f"{self.network}.{self.station}.{self.location}.{self.channel}"


@dataclass
class ArchiveIndex:
    root: str
    fmt: str  # "SDS" | "MSEED_FLAT"
    channels: list[ChannelInfo] = field(default_factory=list)

    # ------------------------------------------------------------------ SDS
    @classmethod
    def scan_sds(cls, root: str) -> "ArchiveIndex":
        idx = cls(root=root, fmt="SDS")
        root_path = Path(root)
        if not root_path.exists():
            return idx

        # SDS: root/YEAR/NET/STA/CHAN.D/files
        _sds_re = re.compile(
            r"^(?P<net>[^.]+)\.(?P<sta>[^.]+)\.(?P<loc>[^.]*)\.(?P<chan>[^.]+)"
            r"\.[DCEHLBTQMS]\.\d{4}\.\d{3}$"
        )
        seen: dict[str, ChannelInfo] = {}

        for year_dir in sorted(root_path.iterdir()):
            if not year_dir.is_dir() or not year_dir.name.isdigit():
                continue
            year = int(year_dir.name)
            for net_dir in year_dir.iterdir():
                if not net_dir.is_dir():
                    continue
                for sta_dir in net_dir.iterdir():
                    if not sta_dir.is_dir():
                        continue
                    for chan_dir in sta_dir.iterdir():
                        if not chan_dir.is_dir():
                            continue
                        for f in chan_dir.iterdir():
                            m = _sds_re.match(f.name)
                            if not m:
                                continue
                            net = m.group("net")
                            sta = m.group("sta")
                            loc = m.group("loc")
                            chan = m.group("chan")
                            doy = int(f.name.rsplit(".", 1)[-1])
                            t = UTCDateTime(year, 1, 1) + (doy - 1) * 86400
                            key = f"{net}.{sta}.{loc}.{chan}"
                            if key not in seen:
                                seen[key] = ChannelInfo(net, sta, loc, chan, t, t)
                            else:
                                if t < seen[key].start:
                                    seen[key].start = t
                                if t > seen[key].end:
                                    seen[key].end = t
                            seen[key].nfiles += 1

        idx.channels = sorted(seen.values(), key=lambda c: c.seed_id)
        return idx

    @classmethod
    def scan_flat(cls, root: str) -> "ArchiveIndex":
        """Flat directory of .mseed / .miniseed files."""
        idx = cls(root=root, fmt="MSEED_FLAT")
        root_path = Path(root)
        if not root_path.exists():
            return idx

        seen: dict[str, ChannelInfo] = {}
        all_files = sorted(root_path.rglob("*.mseed")) + sorted(root_path.rglob("*.miniseed"))
        for f in all_files:
            try:
                st = read(str(f), headonly=True)
            except Exception:
                continue
            for tr in st:
                key = tr.id
                t0, t1 = tr.stats.starttime, tr.stats.endtime
                if key not in seen:
                    seen[key] = ChannelInfo(
                        tr.stats.network, tr.stats.station,
                        tr.stats.location, tr.stats.channel,
                        t0, t1,
                    )
                else:
                    if t0 < seen[key].start:
                        seen[key].start = t0
                    if t1 > seen[key].end:
                        seen[key].end = t1
                seen[key].nfiles += 1

        idx.channels = sorted(seen.values(), key=lambda c: c.seed_id)
        return idx


def get_waveforms_sds(
    root: str,
    network: str,
    station: str,
    location: str,
    channel: str,
    starttime: UTCDateTime,
    endtime: UTCDateTime,
) -> Stream:
    client = SDSClient(root)
    return client.get_waveforms(network, station, location, channel, starttime, endtime)


def get_waveforms_flat(
    root: str,
    seed_id: str,
    starttime: UTCDateTime,
    endtime: UTCDateTime,
) -> Stream:
    net, sta, loc, chan = seed_id.split(".")
    st = Stream()
    for f in Path(root).rglob("*.mseed"):
        try:
            tmp = read(str(f), starttime=starttime, endtime=endtime)
            tmp = tmp.select(network=net, station=sta, location=loc, channel=chan)
            st += tmp
        except Exception:
            pass
    st.merge(method=1, fill_value=0)
    return st


def get_waveforms(cfg: dict, channel: ChannelInfo,
                  starttime: UTCDateTime, endtime: UTCDateTime) -> Stream:
    if cfg.get("archive_format") == "SDS":
        return get_waveforms_sds(
            cfg["archive_dir"],
            channel.network, channel.station,
            channel.location, channel.channel,
            starttime, endtime,
        )
    else:
        return get_waveforms_flat(
            cfg["archive_dir"], channel.seed_id, starttime, endtime
        )


def build_record_url(cfg: dict) -> str:
    """Return a SeisComP recordstream URL for the configured archive."""
    root = cfg.get("archive_dir", "")
    fmt = cfg.get("archive_format", "SDS")
    if fmt == "SDS" and root:
        return f"sdsarchive://{root}"
    elif root:
        return f"file://{root}"
    return cfg.get("record_url", "")
