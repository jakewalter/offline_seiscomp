# Offline SeisComP

A PyQt5 desktop application for examining downloaded seismic datasets and building
manually reviewed earthquake catalogs using [SeisComP](https://www.seiscomp.de/)
tools — without touching a live production database.

---

## Motivation

SeisComP is a powerful seismological processing platform, but its interactive tools
(`scolv`, `scrttv`) assume a running, network-connected system.  Working with
**downloaded or archival datasets** — a regional SDS waveform archive plus a
catalog from an external agency — typically means wrestling with config files,
manually wiring databases, and carefully avoiding side-effects on any production
system.

**Offline SeisComP** wraps that workflow into a single GUI:

- Browse a waveform archive visually before committing to an event
- Load an external QuakeML catalog and inspect origin / magnitude metadata at a glance
- Import selected events into an **isolated project database** and open them in `scolv` for pick review
- Track what `scolv` changed and auto-export only the reviewed events
- Build a clean, manually curated output catalog in SeisComP XML (SC3ML) or QuakeML

---

## Features

### Project Management
Each *project* gets its own MySQL database cloned from the SeisComP schema
template, keeping all picks, origins, and amplitudes completely isolated from any
live system.  Projects are stored in `~/.config/offline_sc/projects.json` and
can be switched at any time.

### Archive Browser
- Scans **SDS** (Standard Data Structure) or flat MSEED archives
- Renders year-scale RMS envelope overviews — one row per channel — so data
  coverage and noise levels are visible at a glance
- Optional **AGC normalisation** to equalise amplitude across quiet and noisy
  channels
- Drag a time window on the overview to open it in the waveform browser

### Waveform Browser
A Snuffler-inspired, QPainter-rendered viewer with:
- Smooth scroll-wheel / trackpad zoom anchored at the cursor
- Keyboard navigation: arrow keys pan, `+`/`-` zoom, `f` fits the full archive,
  `Space`/`b` step forward/backward, `z` toggles Z-only view
- Live waveform reload on demand
- Phase picking (P, S, Pn, Sn, or custom) with colour-coded pick lines

### Catalog Panel
- Load any **QuakeML** file (USGS, ISC, ObsPy-compatible)
- Sortable event table: origin time, lat/lon, depth, magnitude, agency, region
- One-click dispatch of selected events into the project database via `scdispatch`
- Double-click an event to launch `scolv` pointed at that event and project DB
- Launch `scrttv` around an event time for continuous waveform context
- Auto-detects which events were modified while `scolv` was open (via MySQL
  `_last_modified` timestamps) and exports them with `scxmldump`

### Settings
- SeisComP root directory, MySQL database URL, agency ID
- Per-project archive directory and format, inventory (StationXML) file,
  and record-stream URL override
- **Quick Setup**: point at a working folder and the app scans for a catalog XML,
  inventory XML, and waveform archive automatically

---

## Requirements

### SeisComP (required)
A working **SeisComP installation is mandatory**.  The application is a GUI front-end
that drives SeisComP command-line tools; it does not replace them.

Required binaries (expected under `~/seiscomp/bin/` by default, configurable):

| Tool | Purpose |
|---|---|
| `scolv` | Interactive pick / origin review |
| `scrttv` | Continuous waveform viewer |
| `scdispatch` | Import XML events into the database |
| `scxmldump` | Export events from the database to XML |

A running **MySQL / MariaDB** server is also required — the same one SeisComP uses.
The default connection string is `mysql://sysop:sysop@localhost/seiscomp`; change
it in Settings.

### Python
- Python ≥ 3.8
- PyQt5 ≥ 5.12
- ObsPy ≥ 1.3
- matplotlib ≥ 3.5
- numpy ≥ 1.21
- pymysql (for direct DB queries during export auto-detection)

---

## Installation

```bash
# 1. Clone the repository
git clone https://github.com/jakewalter/offline_seiscomp.git
cd offline_seiscomp

# 2. (Recommended) create and activate a virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 3. Install Python dependencies
pip install obspy PyQt5 matplotlib numpy pymysql

# 4. Make the launch script executable
chmod +x scripts/run.sh
```

> **Note:** If your SeisComP is not at `~/seiscomp`, set the `SEISCOMP_ROOT`
> environment variable before running, or update the path in the Settings panel.

### Optional: desktop launcher

Copy the provided `.desktop` file to integrate with your desktop environment:

```bash
cp scripts/offline_seiscomp.desktop ~/.local/share/applications/
```

---

## Running

```bash
# From the project directory, using the launch script (sets up paths automatically)
./scripts/run.sh

# Or directly, if your environment is already configured
python3 main.py
```

The launch script (`scripts/run.sh`) adds the SeisComP library paths to
`LD_LIBRARY_PATH`, `PATH`, and `PYTHONPATH` automatically.

---

## Typical Workflow

1. **Create a project** — give it a name; a dedicated database is provisioned
2. **Settings** — point to your SeisComP root, database, SDS archive, and
   StationXML inventory
3. **Catalog** — load a QuakeML file; review the event table; select events and
   dispatch them into the project database
4. **Review** — double-click an event to open `scolv`; adjust picks, relocate,
   accept; close `scolv` when done
5. **Export** — the app detects which events were modified and exports them to
   SC3ML; repeat for the next batch
6. **Archive Browser** — use independently to explore data coverage or zoom into
   a time window for an event not yet in any catalog

---

## Configuration File

Settings are stored at `~/.config/offline_sc/config.json`.  Projects list is at
`~/.config/offline_sc/projects.json`.  Both are created automatically on first
run.

---

## License

MIT
