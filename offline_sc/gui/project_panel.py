"""Project Manager panel — create, select, and manage project-specific databases."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PyQt5.QtCore import Qt, QThread, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from offline_sc.core import project as proj_core
from offline_sc.utils import config as cfg_mod


# ─────────────────────────────────── background workers ────────────────────────

class _CreateDBWorker(QThread):
    finished = pyqtSignal(bool, str)

    def __init__(self, project: proj_core.Project, base_cfg: dict):
        super().__init__()
        self.project = project
        self.base_cfg = base_cfg

    def run(self):
        ok, msg = proj_core.create_project_db(
            self.project,
            self.base_cfg["db_url"],
            self.base_cfg["seiscomp_root"],
        )
        self.finished.emit(ok, msg)


# ─────────────────────────────────── new project dialog ────────────────────────

class _NewProjectDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("New Project")
        self.setMinimumWidth(520)
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self._name = QLineEdit()
        self._name.setPlaceholderText("e.g. west_tx_jan2024")
        self._name.textChanged.connect(self._auto_db_name)
        form.addRow("Project name:", self._name)

        self._desc = QLineEdit()
        self._desc.setPlaceholderText("Short description")
        form.addRow("Description:", self._desc)

        self._db_name = QLineEdit()
        self._db_name.setPlaceholderText("auto-generated")
        form.addRow("MySQL DB name:", self._db_name)

        self._arc_dir = QLineEdit()
        btn_arc = QPushButton("…"); btn_arc.setFixedWidth(26)
        btn_arc.clicked.connect(lambda: self._browse_dir(self._arc_dir))
        arc_row = QHBoxLayout()
        arc_row.addWidget(self._arc_dir); arc_row.addWidget(btn_arc)
        form.addRow("Archive directory:", arc_row)

        self._inv = QLineEdit()
        btn_inv = QPushButton("…"); btn_inv.setFixedWidth(26)
        btn_inv.clicked.connect(self._browse_inv)
        inv_row = QHBoxLayout()
        inv_row.addWidget(self._inv); inv_row.addWidget(btn_inv)
        form.addRow("Inventory (StationXML):", inv_row)

        self._cat = QLineEdit()
        btn_cat = QPushButton("…"); btn_cat.setFixedWidth(26)
        btn_cat.clicked.connect(self._browse_cat)
        cat_row = QHBoxLayout()
        cat_row.addWidget(self._cat); cat_row.addWidget(btn_cat)
        form.addRow("Initial catalog (QuakeML):", cat_row)

        self._rev_dir = QLineEdit()
        btn_rev = QPushButton("…"); btn_rev.setFixedWidth(26)
        btn_rev.clicked.connect(lambda: self._browse_dir(self._rev_dir))
        rev_row = QHBoxLayout()
        rev_row.addWidget(self._rev_dir); rev_row.addWidget(btn_rev)
        form.addRow("Reviewed output dir:", rev_row)

        layout.addLayout(form)

        self._create_db_cb = _CheckBox("Create MySQL database now")
        self._create_db_cb.setChecked(True)
        layout.addWidget(self._create_db_cb)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def _auto_db_name(self, text: str):
        self._db_name.setPlaceholderText(f"sc_{proj_core._sanitize(text)}")

    def _browse_dir(self, edit: QLineEdit):
        d = QFileDialog.getExistingDirectory(self, "Select directory", edit.text())
        if d:
            edit.setText(d)

    def _browse_inv(self):
        p, _ = QFileDialog.getOpenFileName(self, "Select StationXML", "",
                                           "StationXML (*.xml);;All (*)")
        if p:
            self._inv.setText(p)

    def _browse_cat(self):
        p, _ = QFileDialog.getOpenFileName(self, "Select QuakeML catalog", "",
                                           "QuakeML (*.xml *.quakeml);;All (*)")
        if p:
            self._cat.setText(p)

    def get_project(self) -> proj_core.Project:
        name = self._name.text().strip() or "unnamed"
        db_name = self._db_name.text().strip() or f"sc_{proj_core._sanitize(name)}"
        rev = self._rev_dir.text().strip() or str(
            Path.home() / "offline_seiscomp_projects" / proj_core._sanitize(name) / "reviewed"
        )
        return proj_core.Project(
            name=name,
            description=self._desc.text().strip(),
            db_name=db_name,
            archive_dir=self._arc_dir.text().strip(),
            inventory_file=self._inv.text().strip(),
            catalog_file=self._cat.text().strip(),
            reviewed_dir=rev,
        )

    def should_create_db(self) -> bool:
        return self._create_db_cb.isChecked()


# ─────────────────────────────────── main panel ────────────────────────────────

class ProjectPanel(QWidget):
    """Project manager: create, select, delete projects; each gets its own DB."""

    project_activated = pyqtSignal(object)   # Project

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self._active_project: Optional[proj_core.Project] = None
        self._worker: Optional[_CreateDBWorker] = None
        self._build_ui()
        self._refresh_list()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        lbl = QLabel("Projects")
        lbl.setStyleSheet("font-size:13px; font-weight:bold; color:#333333;")
        layout.addWidget(lbl)

        self._list = QListWidget()
        self._list.setStyleSheet(
            "background:#ffffff; color:#222222; font-size:12px; border:1px solid #cccccc;"
        )
        self._list.itemDoubleClicked.connect(self._on_double_click)
        layout.addWidget(self._list, 1)

        btn_row = QHBoxLayout()
        btn_new = QPushButton("New Project…")
        btn_new.clicked.connect(self._new_project)
        btn_activate = QPushButton("Activate")
        btn_activate.setStyleSheet(
            "QPushButton { background:#1976d2; color:white; padding:4px 12px; border-radius:3px; }"
        )
        btn_activate.clicked.connect(self._activate_selected)
        btn_delete = QPushButton("Delete…")
        btn_delete.clicked.connect(self._delete_project)
        btn_row.addWidget(btn_new)
        btn_row.addStretch(1)
        btn_row.addWidget(btn_activate)
        btn_row.addWidget(btn_delete)
        layout.addLayout(btn_row)

        # Active project display
        info_group = QGroupBox("Active project")
        info_group.setStyleSheet(
            "QGroupBox { color:#444444; border:1px solid #cccccc; margin-top:6px; }"
            "QGroupBox::title { subcontrol-origin:margin; left:8px; }"
        )
        info_v = QVBoxLayout(info_group)
        self._active_lbl = QLabel("None — using global SeisComP database")
        self._active_lbl.setStyleSheet("color:#666666; font-size:11px; padding:4px;")
        self._active_lbl.setWordWrap(True)
        info_v.addWidget(self._active_lbl)
        layout.addWidget(info_group)

        # Log
        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setMaximumHeight(90)
        self._log.setStyleSheet(
            "background:#f8f8f8; color:#2e7d32; font-family:monospace; font-size:11px; "
            "border:1px solid #dddddd;"
        )
        layout.addWidget(self._log)

    # ─────────────────────────────────── list ─────────────────────────────────

    def _refresh_list(self):
        self._list.clear()
        for p in proj_core.load_projects():
            item = QListWidgetItem(
                f"{p.name}  ·  {p.db_name}  ·  {p.description or '(no description)'}"
            )
            item.setData(Qt.UserRole, p)
            if self._active_project and p.name == self._active_project.name:
                item.setForeground(Qt.cyan)
                item.setText("★ " + item.text())
            self._list.addItem(item)

    def _selected_project(self) -> Optional[proj_core.Project]:
        items = self._list.selectedItems()
        return items[0].data(Qt.UserRole) if items else None

    def _on_double_click(self, item: QListWidgetItem):
        self._activate_selected()

    # ─────────────────────────────────── create ───────────────────────────────

    def _new_project(self):
        dlg = _NewProjectDialog(self)
        if dlg.exec_() != QDialog.Accepted:
            return
        project = dlg.get_project()
        if not project.name:
            QMessageBox.warning(self, "Invalid", "Project name is required.")
            return

        # Create reviewed dir
        Path(project.reviewed_dir).mkdir(parents=True, exist_ok=True)

        proj_core.save_project(project)
        self._refresh_list()

        if dlg.should_create_db():
            self._log_msg(f"Creating database '{project.db_name}' …")
            self._worker = _CreateDBWorker(project, self.cfg)
            self._worker.finished.connect(
                lambda ok, msg: self._on_db_created(ok, msg, project)
            )
            self._worker.start()
        else:
            self._log_msg(f"Project '{project.name}' saved (DB creation skipped).")

    @pyqtSlot(bool, str)
    def _on_db_created(self, ok: bool, msg: str, project: proj_core.Project):
        if ok:
            self._log_msg(f"DB '{project.db_name}': {msg}")
        else:
            self._log_msg(f"DB creation failed: {msg}", error=True)

    # ─────────────────────────────────── activate ─────────────────────────────

    def _activate_selected(self):
        p = self._selected_project()
        if p is None:
            QMessageBox.information(self, "No selection", "Select a project first.")
            return
        self._activate(p)

    def _activate(self, project: proj_core.Project):
        self._active_project = project
        overlay = project.as_cfg_overlay(self.cfg)
        self._active_lbl.setText(
            f"<b>{project.name}</b>  ·  DB: {project.db_name}<br>"
            f"Archive: {project.archive_dir or '(global)'}<br>"
            f"Reviewed → {project.reviewed_dir}"
        )
        self._refresh_list()
        self._log_msg(f"Activated project '{project.name}'.")
        self.project_activated.emit(project)

    # ─────────────────────────────────── delete ───────────────────────────────

    def _delete_project(self):
        p = self._selected_project()
        if p is None:
            return
        reply = QMessageBox.question(
            self, "Delete project",
            f"Delete project '{p.name}'?\n\n"
            f"This removes it from the list. To also drop the MySQL database "
            f"'{p.db_name}' check the option below.",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        drop_reply = QMessageBox.question(
            self, "Drop database?",
            f"Also DROP MySQL database '{p.db_name}'?\n\nThis is IRREVERSIBLE.",
            QMessageBox.Yes | QMessageBox.No,
        )
        if drop_reply == QMessageBox.Yes:
            ok, msg = proj_core.drop_project_db(p, self.cfg["db_url"])
            self._log_msg(f"Drop DB: {msg}", error=not ok)

        if self._active_project and self._active_project.name == p.name:
            self._active_project = None
            self._active_lbl.setText("None — using global SeisComP database")

        proj_core.delete_project(p.name)
        self._refresh_list()
        self._log_msg(f"Deleted project '{p.name}'.")

    # ─────────────────────────────────── helpers ──────────────────────────────

    def _log_msg(self, msg: str, error: bool = False):
        color = "#c62828" if error else "#2e7d32"
        self._log.append(f'<span style="color:{color}">{msg}</span>')

    def update_config(self, cfg: dict):
        self.cfg = cfg

    @property
    def active_project(self) -> Optional[proj_core.Project]:
        return self._active_project


# ─────────────────────────────────── tiny helper ──────────────────────────────

class _CheckBox(QPushButton):
    """Simple toggle button acting as a checkbox (avoids style issues)."""
    def __init__(self, label: str, parent=None):
        super().__init__(label, parent)
        self.setCheckable(True)
        self.setStyleSheet(
            "QPushButton { text-align:left; padding:4px 8px; border:1px solid #cccccc; "
            "background:#f5f5f5; color:#333333; }"
            "QPushButton:checked { background:#e8f5e9; color:#2e7d32; border-color:#4caf50; }"
        )
