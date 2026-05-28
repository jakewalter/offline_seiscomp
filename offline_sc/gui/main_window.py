"""Main application window with tabbed interface."""
from __future__ import annotations

import subprocess

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFont, QPalette, QColor, QIcon
from PyQt5.QtWidgets import (
    QAction,
    QLabel,
    QMainWindow,
    QMenuBar,
    QMessageBox,
    QStatusBar,
    QTabWidget,
    QToolBar,
    QWidget,
)

from offline_sc.gui.catalog_panel import CatalogPanel
from offline_sc.gui.archive_panel import ArchiveBrowserPanel
from offline_sc.gui.settings_panel import SettingsPanel
from offline_sc.gui.project_panel import ProjectPanel
from offline_sc.utils import config as cfg_mod


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = cfg_mod.load()
        self.setWindowTitle("Offline SeisComP")
        self.setMinimumSize(1280, 800)
        self._apply_light_theme()
        self._build_ui()
        self._check_lingering_scolv()

    # ─────────────────────────────────── UI construction ──────────────────────

    def _build_ui(self):
        self._tabs = QTabWidget()
        self._tabs.setTabPosition(QTabWidget.North)
        self._tabs.setStyleSheet(
            "QTabWidget::pane { border:1px solid #cccccc; }"
            "QTabBar::tab { background:#eeeeee; color:#666666; padding:8px 18px; "
            "               border:1px solid #cccccc; border-bottom:none; "
            "               border-radius:4px 4px 0 0; margin-right:2px; }"
            "QTabBar::tab:selected { background:#ffffff; color:#111111; "
            "                        font-weight:bold; }"
            "QTabBar::tab:hover { background:#f5f5f5; color:#333333; }"
        )

        self._catalog_panel = CatalogPanel(self.cfg)
        self._archive_panel = ArchiveBrowserPanel(self.cfg)
        self._project_panel = ProjectPanel(self.cfg)
        self._settings_panel = SettingsPanel(self.cfg)

        self._tabs.addTab(self._catalog_panel, "Catalog / Events")
        self._tabs.addTab(self._archive_panel, "Archive Browser")
        self._tabs.addTab(self._project_panel, "Projects")
        self._tabs.addTab(self._settings_panel, "Settings")

        self.setCentralWidget(self._tabs)

        self._settings_panel.config_changed.connect(self._on_config_changed)
        self._project_panel.project_activated.connect(self._on_project_activated)
        self._catalog_panel.catalog_loaded.connect(self._archive_panel.set_catalog)

        # ── status bar ────────────────────────────────────────────────────
        sb = self.statusBar()
        sb.setStyleSheet("background:#f0f0f0; color:#777777; font-size:10px;")
        self._update_status(self.cfg)

        # ── menu bar ──────────────────────────────────────────────────────
        mb = self.menuBar()
        mb.setStyleSheet(
            "QMenuBar { background:#f0f0f0; color:#333333; }"
            "QMenuBar::item:selected { background:#dddddd; }"
            "QMenu { background:#ffffff; color:#333333; border:1px solid #cccccc; }"
            "QMenu::item:selected { background:#e0e8f4; }"
        )

        file_menu = mb.addMenu("&File")
        act_settings = QAction("&Settings", self)
        act_settings.triggered.connect(
            lambda: self._tabs.setCurrentWidget(self._settings_panel)
        )
        act_quit = QAction("&Quit", self)
        act_quit.setShortcut("Ctrl+Q")
        act_quit.triggered.connect(self.close)
        file_menu.addAction(act_settings)
        file_menu.addSeparator()
        file_menu.addAction(act_quit)

        catalog_menu = mb.addMenu("&Catalog")
        act_load = QAction("&Load QuakeML…", self)
        act_load.setShortcut("Ctrl+O")
        act_load.triggered.connect(self._catalog_panel._browse_catalog)
        catalog_menu.addAction(act_load)

        archive_menu = mb.addMenu("&Archive")
        act_open_arc = QAction("&Open Archive…", self)
        act_open_arc.triggered.connect(self._archive_panel._open_archive)
        archive_menu.addAction(act_open_arc)

    # ─────────────────────────────────── config propagation ───────────────────

    def _on_config_changed(self, cfg: dict):
        self.cfg = cfg
        self._catalog_panel.update_config(cfg)
        self._archive_panel.update_config(cfg)
        self._project_panel.update_config(cfg)
        self._update_status(cfg)

    def _on_project_activated(self, project):
        """Overlay project settings onto the live config and propagate."""
        overlay = project.as_cfg_overlay(self.cfg)
        self.cfg = overlay
        self._catalog_panel.update_config(overlay)
        self._archive_panel.update_config(overlay)
        self._update_status(overlay)

    def _update_status(self, cfg: dict):
        sb = self.statusBar()
        sb.showMessage(
            f"SeisComP: {cfg.get('seiscomp_root', '?')}   |   "
            f"Archive: {cfg.get('archive_dir', 'not set')}   |   "
            f"DB: {cfg.get('db_url', '?')}"
        )

    # ─────────────────────────────────── startup checks ──────────────────────

    def _check_lingering_scolv(self):
        """Detect running scolv instances and offer to kill them."""
        try:
            r = subprocess.run(
                ["pgrep", "-a", "scolv"], capture_output=True, text=True
            )
            lines = [l.strip() for l in r.stdout.strip().splitlines() if l.strip()]
        except Exception:
            return

        if not lines:
            return

        pids = []
        for line in lines:
            parts = line.split(None, 1)
            if parts:
                try:
                    pids.append(int(parts[0]))
                except ValueError:
                    pass

        if not pids:
            return

        msg = (
            f"Found {len(pids)} lingering scolv process(es) from a previous session.\n\n"
            + "\n".join(lines[:6])
            + ("\n…" if len(lines) > 6 else "")
            + "\n\nThese can prevent new scolv instances from opening correctly.\n"
            "Kill them now?"
        )
        reply = QMessageBox.question(
            self, "Lingering scolv processes", msg,
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if reply == QMessageBox.Yes:
            for pid in pids:
                try:
                    subprocess.run(["kill", "-9", str(pid)], check=False)
                except Exception:
                    pass
            self.statusBar().showMessage(
                f"Killed {len(pids)} scolv process(es).  " + self.statusBar().currentMessage(),
                5000,
            )

    # ─────────────────────────────────── light theme ──────────────────────────

    def _apply_light_theme(self):
        palette = QPalette()
        bg      = QColor(250, 250, 250)
        alt     = QColor(238, 238, 238)
        text    = QColor(33, 33, 33)
        highlight = QColor(25, 118, 210)
        palette.setColor(QPalette.Window,          bg)
        palette.setColor(QPalette.WindowText,      text)
        palette.setColor(QPalette.Base,            QColor(255, 255, 255))
        palette.setColor(QPalette.AlternateBase,   QColor(245, 245, 245))
        palette.setColor(QPalette.ToolTipBase,     bg)
        palette.setColor(QPalette.ToolTipText,     text)
        palette.setColor(QPalette.Text,            text)
        palette.setColor(QPalette.Button,          alt)
        palette.setColor(QPalette.ButtonText,      text)
        palette.setColor(QPalette.BrightText,      Qt.red)
        palette.setColor(QPalette.Highlight,       highlight)
        palette.setColor(QPalette.HighlightedText, Qt.white)
        self.setPalette(palette)
