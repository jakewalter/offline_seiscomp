"""Settings panel — edit config values and test SeisComP connectivity."""
from __future__ import annotations

from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from offline_sc.utils import config as cfg_mod
from offline_sc.utils.folder_scan import scan_working_folder


class SettingsPanel(QWidget):
    config_changed = pyqtSignal(dict)

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        # ── Working folder quick-setup ───────────────────────────────
        wf_group = QGroupBox("Quick Setup — Working Folder")
        wf_group.setStyleSheet(
            "QGroupBox { color:#1565c0; border:1px solid #90a4c0; margin-top:6px; }"
            "QGroupBox::title { subcontrol-origin:margin; left:8px; }"
        )
        wf_h = QHBoxLayout(wf_group)
        self._wf_dir = self._line(self.cfg.get("working_folder", ""))
        self._wf_dir.setPlaceholderText(
            "Select a folder that contains your catalog XML, inventory XML, and waveform archive…"
        )
        btn_wf_browse = QPushButton("Browse…")
        btn_wf_browse.clicked.connect(self._pick_working_folder)
        btn_wf_scan = QPushButton("Scan & Apply")
        btn_wf_scan.setStyleSheet(
            "QPushButton { background:#1565c0; color:white; padding:4px 12px; border-radius:3px; }"
            "QPushButton:hover { background:#0d47a1; }"
        )
        btn_wf_scan.clicked.connect(self._scan_working_folder)
        wf_h.addWidget(self._wf_dir, 1)
        wf_h.addWidget(btn_wf_browse)
        wf_h.addWidget(btn_wf_scan)
        layout.addWidget(wf_group)

        # ── SeisComP section ─────────────────────────────────────────────
        sc_group = QGroupBox("SeisComP")
        sc_group.setStyleSheet(
            "QGroupBox { color:#444444; border:1px solid #cccccc; margin-top:6px; }"
            "QGroupBox::title { subcontrol-origin:margin; left:8px; }"
        )
        sc_form = QFormLayout(sc_group)

        self._sc_root = self._line(self.cfg.get("seiscomp_root", ""))
        btn_sc_root = QPushButton("…")
        btn_sc_root.setFixedWidth(28)
        btn_sc_root.clicked.connect(
            lambda: self._pick_dir(self._sc_root)
        )
        root_row = QHBoxLayout()
        root_row.addWidget(self._sc_root)
        root_row.addWidget(btn_sc_root)
        sc_form.addRow("SeisComP root:", root_row)

        self._db_url = self._line(self.cfg.get("db_url", ""))
        sc_form.addRow("Database URL:", self._db_url)

        self._agency = self._line(self.cfg.get("agency_id", ""))
        sc_form.addRow("Agency ID:", self._agency)

        btn_test_db = QPushButton("Test DB connection")
        btn_test_db.clicked.connect(self._test_db)
        sc_form.addRow("", btn_test_db)

        layout.addWidget(sc_group)

        # ── Archive section ──────────────────────────────────────────────
        arc_group = QGroupBox("Waveform Archive")
        arc_group.setStyleSheet(
            "QGroupBox { color:#aaa; border:1px solid #333; margin-top:6px; }"
            "QGroupBox::title { subcontrol-origin:margin; left:8px; }"
        )
        arc_form = QFormLayout(arc_group)

        self._arc_dir = self._line(self.cfg.get("archive_dir", ""))
        btn_arc = QPushButton("…")
        btn_arc.setFixedWidth(28)
        btn_arc.clicked.connect(lambda: self._pick_dir(self._arc_dir))
        arc_row = QHBoxLayout()
        arc_row.addWidget(self._arc_dir)
        arc_row.addWidget(btn_arc)
        arc_form.addRow("Archive directory:", arc_row)

        self._inv_file = self._line(self.cfg.get("inventory_file", ""))
        self._inv_file.setPlaceholderText("StationXML file — required for scolv/scrttv station metadata")
        btn_inv = QPushButton("…")
        btn_inv.setFixedWidth(28)
        btn_inv.clicked.connect(self._pick_inventory)
        inv_row = QHBoxLayout()
        inv_row.addWidget(self._inv_file)
        inv_row.addWidget(btn_inv)
        arc_form.addRow("Station inventory (XML):", inv_row)

        self._last_catalog_edit = self._line(self.cfg.get("last_catalog", ""))
        self._last_catalog_edit.setPlaceholderText("QuakeML catalog file — auto-loaded on startup")
        btn_cat = QPushButton("…")
        btn_cat.setFixedWidth(28)
        btn_cat.clicked.connect(self._pick_catalog)
        cat_row = QHBoxLayout()
        cat_row.addWidget(self._last_catalog_edit)
        cat_row.addWidget(btn_cat)
        arc_form.addRow("Default catalog:", cat_row)

        self._rec_url = self._line(self.cfg.get("record_url", ""))
        self._rec_url.setPlaceholderText(
            "Leave blank to auto-derive from archive dir (e.g. sdsarchive:///...)"
        )
        arc_form.addRow("Record URL override:", self._rec_url)

        layout.addWidget(arc_group)

        # ── Output ──────────────────────────────────────────────────────
        out_group = QGroupBox("Output")
        out_group.setStyleSheet(
            "QGroupBox { color:#aaa; border:1px solid #333; margin-top:6px; }"
            "QGroupBox::title { subcontrol-origin:margin; left:8px; }"
        )
        out_form = QFormLayout(out_group)

        self._rev_dir = self._line(self.cfg.get("reviewed_dir", ""))
        self._rev_dir.setPlaceholderText("Directory where reviewed events are saved after scolv closes")
        btn_rev = QPushButton("…")
        btn_rev.setFixedWidth(28)
        btn_rev.clicked.connect(lambda: self._pick_dir(self._rev_dir))
        rev_row = QHBoxLayout()
        rev_row.addWidget(self._rev_dir)
        rev_row.addWidget(btn_rev)
        out_form.addRow("Reviewed output dir:", rev_row)

        layout.addWidget(out_group)

        # ── scolv / scrttv extra args ────────────────────────────────────
        tool_group = QGroupBox("Tool arguments")
        tool_group.setStyleSheet(
            "QGroupBox { color:#aaa; border:1px solid #333; margin-top:6px; }"
            "QGroupBox::title { subcontrol-origin:margin; left:8px; }"
        )
        tool_form = QFormLayout(tool_group)
        self._scolv_args = self._line(self.cfg.get("scolv_extra_args", ""))
        tool_form.addRow("scolv extra args:", self._scolv_args)
        self._scrttv_args = self._line(self.cfg.get("scrttv_extra_args", ""))
        tool_form.addRow("scrttv extra args:", self._scrttv_args)
        layout.addWidget(tool_group)

        # ── save ─────────────────────────────────────────────────────────
        btn_save = QPushButton("Save Settings")
        btn_save.setStyleSheet(
            "QPushButton { background:#1976d2; color:white; padding:6px 18px; "
            "border-radius:4px; }"
            "QPushButton:hover { background:#1565c0; }"
        )
        btn_save.clicked.connect(self._save)
        layout.addWidget(btn_save)

        self._result = QTextEdit()
        self._result.setReadOnly(True)
        self._result.setMaximumHeight(80)
        self._result.setStyleSheet(
            "background:#f8f8f8; color:#2e7d32; font-family:monospace; font-size:11px; "
            "border:1px solid #dddddd;"
        )
        layout.addWidget(self._result)
        layout.addStretch(1)

    def _line(self, text: str) -> QLineEdit:
        w = QLineEdit(text)
        w.setStyleSheet(
            "background:#ffffff; color:#222222; border:1px solid #cccccc; padding:3px;"
        )
        return w

    def _pick_working_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Select Working Folder",
                                              self._wf_dir.text())
        if d:
            self._wf_dir.setText(d)

    def _scan_working_folder(self):
        folder = self._wf_dir.text().strip()
        if not folder:
            QMessageBox.information(self, "No folder", "Enter or browse for a working folder first.")
            return
        found = scan_working_folder(folder)
        applied = []
        if found.get("inventory_file"):
            self._inv_file.setText(found["inventory_file"])
            applied.append(f"Inventory: {found['inventory_file']}")
        if found.get("last_catalog"):
            self._last_catalog_edit.setText(found["last_catalog"])
            applied.append(f"Catalog: {found['last_catalog']}")
        if found.get("archive_dir"):
            self._arc_dir.setText(found["archive_dir"])
            applied.append(f"Archive ({found['archive_format']}): {found['archive_dir']}")
        if applied:
            self._result.append(
                '<span style="color:#1565c0">Scan found:<br>' +
                "<br>".join(f"  {a}" for a in applied) +
                "</span>"
            )
        else:
            self._result.append(
                '<span style="color:#e65100">Nothing detected in that folder.</span>'
            )

    def _pick_dir(self, line_edit: QLineEdit):
        d = QFileDialog.getExistingDirectory(self, "Select directory",
                                              line_edit.text())
        if d:
            line_edit.setText(d)

    def _pick_catalog(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select QuakeML Catalog", self._last_catalog_edit.text(),
            "QuakeML / XML (*.xml *.quakeml *.qml);;All files (*)"
        )
        if path:
            self._last_catalog_edit.setText(path)

    def _pick_inventory(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Station Inventory", self._inv_file.text(),
            "StationXML (*.xml);;All files (*)"
        )
        if path:
            self._inv_file.setText(path)

    def _save(self):
        self.cfg["working_folder"] = self._wf_dir.text().strip()
        self.cfg["seiscomp_root"] = self._sc_root.text().strip()
        self.cfg["db_url"] = self._db_url.text().strip()
        self.cfg["agency_id"] = self._agency.text().strip()
        self.cfg["archive_dir"] = self._arc_dir.text().strip()
        self.cfg["inventory_file"] = self._inv_file.text().strip()
        self.cfg["last_catalog"] = self._last_catalog_edit.text().strip()
        self.cfg["record_url"] = self._rec_url.text().strip()
        self.cfg["reviewed_dir"] = self._rev_dir.text().strip()
        self.cfg["scolv_extra_args"] = self._scolv_args.text().strip()
        self.cfg["scrttv_extra_args"] = self._scrttv_args.text().strip()
        cfg_mod.save(self.cfg)
        self._result.append("Settings saved.")
        self.config_changed.emit(self.cfg)

    def _test_db(self):
        import subprocess
        from pathlib import Path
        sc_root = self._sc_root.text().strip()
        db_url = self._db_url.text().strip()
        scdb_bin = str(Path(sc_root) / "bin" / "scdb")
        try:
            r = subprocess.run(
                [scdb_bin, "-d", db_url, "--check"],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode == 0:
                self._result.append(
                    '<span style="color:#4caf50">DB connection OK.</span>'
                )
            else:
                self._result.append(
                    f'<span style="color:#ef5350">DB check failed:\n{r.stderr}</span>'
                )
        except Exception as exc:
            self._result.append(
                f'<span style="color:#ef5350">Error: {exc}</span>'
            )
