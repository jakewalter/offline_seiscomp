"""Project management — each project gets its own MySQL database.

A project isolates all SeisComP work (events, picks, origins, amplitudes)
so that reviewed offline data never touches the live production database.

MySQL schema is cloned from the template database at creation time.
scolv/scrttv/scxmldump are all pointed at the project DB, not the global one.
"""
from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Optional


_PROJECTS_FILE = Path.home() / ".config" / "offline_sc" / "projects.json"
_SAFE_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{0,62}$")


# ─────────────────────────────────── data model ───────────────────────────────

class Project:
    """Represents a named offline-SeisComP project with its own DB."""

    def __init__(
        self,
        name: str,
        description: str = "",
        db_name: str = "",
        archive_dir: str = "",
        archive_format: str = "SDS",
        inventory_file: str = "",
        catalog_file: str = "",
        reviewed_dir: str = "",
        created: str = "",
    ):
        self.name = name
        self.description = description
        # MySQL database name (must be a valid identifier)
        self.db_name = db_name or f"sc_{_sanitize(name)}"
        self.archive_dir = archive_dir
        self.archive_format = archive_format
        self.inventory_file = inventory_file
        self.catalog_file = catalog_file
        self.reviewed_dir = reviewed_dir or str(
            Path.home() / "offline_seiscomp_projects" / _sanitize(name) / "reviewed"
        )
        self.created = created or datetime.utcnow().isoformat()

    def db_url(self, base_url: str) -> str:
        """Swap the database name in a base mysql:// URL."""
        # mysql://user:pass@host/OLD_DB → mysql://user:pass@host/NEW_DB
        parts = base_url.rsplit("/", 1)
        return parts[0] + "/" + self.db_name

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "db_name": self.db_name,
            "archive_dir": self.archive_dir,
            "archive_format": self.archive_format,
            "inventory_file": self.inventory_file,
            "catalog_file": self.catalog_file,
            "reviewed_dir": self.reviewed_dir,
            "created": self.created,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Project":
        return cls(**d)

    def as_cfg_overlay(self, base_cfg: dict) -> dict:
        """Return a copy of base_cfg with this project's values overlaid."""
        overlay = dict(base_cfg)
        overlay["db_url"] = self.db_url(base_cfg.get("db_url", ""))
        overlay["archive_dir"] = self.archive_dir or base_cfg.get("archive_dir", "")
        overlay["archive_format"] = self.archive_format
        overlay["inventory_file"] = self.inventory_file or base_cfg.get("inventory_file", "")
        overlay["last_catalog"] = self.catalog_file or base_cfg.get("last_catalog", "")
        overlay["reviewed_dir"] = self.reviewed_dir
        return overlay


# ─────────────────────────────────── persistence ─────────────────────────────

def load_projects() -> list[Project]:
    if not _PROJECTS_FILE.exists():
        return []
    with open(_PROJECTS_FILE) as f:
        data = json.load(f)
    return [Project.from_dict(d) for d in data]


def save_projects(projects: list[Project]) -> None:
    _PROJECTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(_PROJECTS_FILE, "w") as f:
        json.dump([p.to_dict() for p in projects], f, indent=2)


def get_project(name: str) -> Optional[Project]:
    for p in load_projects():
        if p.name == name:
            return p
    return None


def save_project(project: Project) -> None:
    projects = load_projects()
    for i, p in enumerate(projects):
        if p.name == project.name:
            projects[i] = project
            save_projects(projects)
            return
    projects.append(project)
    save_projects(projects)


def delete_project(name: str) -> None:
    projects = [p for p in load_projects() if p.name != name]
    save_projects(projects)


# ─────────────────────────────────── DB lifecycle ────────────────────────────

def create_project_db(
    project: Project,
    template_db_url: str,
    seiscomp_root: str,
) -> tuple[bool, str]:
    """Create the project's MySQL database by cloning the SC schema.

    Copies the *structure only* (no data rows) from the template database,
    then imports the inventory and any existing catalog if set.
    """
    try:
        import pymysql
    except ImportError:
        return False, "pymysql not installed (pip install pymysql)"

    host, user, password, _tmpl_db = _parse_mysql_url(template_db_url)
    if not host:
        return False, f"Could not parse DB URL: {template_db_url}"

    db_name = project.db_name
    if not _SAFE_NAME_RE.match(db_name):
        return False, f"Unsafe DB name: {db_name!r}  (use letters, digits, underscores, start with letter)"

    try:
        conn = pymysql.connect(
            host=host, user=user, password=password, connect_timeout=5
        )
        cur = conn.cursor()

        # Check it doesn't already exist
        cur.execute(f"SHOW DATABASES LIKE %s", (db_name,))
        if cur.fetchone():
            return False, f"Database '{db_name}' already exists."

        # Create the database
        cur.execute(f"CREATE DATABASE `{db_name}` CHARACTER SET utf8 COLLATE utf8_bin")

        # Clone the schema (structure only) from template
        cur.execute(f"USE `{_tmpl_db}`")
        cur.execute("SHOW TABLES")
        tables = [r[0] for r in cur.fetchall()]
        conn.commit()
        conn.close()

        # Use mysqldump --no-data to clone schema
        dump_cmd = [
            "mysqldump",
            f"--host={host}", f"--user={user}", f"--password={password}",
            "--no-data", "--routines", "--triggers", _tmpl_db,
        ]
        restore_cmd = [
            "mysql",
            f"--host={host}", f"--user={user}", f"--password={password}",
            db_name,
        ]

        dump_proc = subprocess.Popen(dump_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        restore_proc = subprocess.Popen(
            restore_cmd, stdin=dump_proc.stdout,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        dump_proc.stdout.close()
        _, restore_err = restore_proc.communicate(timeout=60)
        dump_proc.wait(timeout=60)

        if restore_proc.returncode != 0:
            return False, f"Schema clone failed: {restore_err.decode()}"

        return True, f"Created database '{db_name}' with SeisComP schema."

    except subprocess.TimeoutExpired:
        return False, "mysqldump/mysql timed out during schema clone."
    except Exception as exc:
        return False, str(exc)


def drop_project_db(
    project: Project,
    template_db_url: str,
) -> tuple[bool, str]:
    """Drop the project's MySQL database (irreversible)."""
    try:
        import pymysql
        host, user, password, _ = _parse_mysql_url(template_db_url)
        conn = pymysql.connect(host=host, user=user, password=password, connect_timeout=5)
        cur = conn.cursor()
        cur.execute(f"DROP DATABASE IF EXISTS `{project.db_name}`")
        conn.commit()
        conn.close()
        return True, f"Dropped database '{project.db_name}'."
    except Exception as exc:
        return False, str(exc)


def list_project_dbs(template_db_url: str) -> list[str]:
    """Return names of all SC-schema databases visible on this server."""
    try:
        import pymysql
        host, user, password, _ = _parse_mysql_url(template_db_url)
        conn = pymysql.connect(host=host, user=user, password=password, connect_timeout=5)
        cur = conn.cursor()
        cur.execute("SHOW DATABASES")
        dbs = [r[0] for r in cur.fetchall()]
        conn.close()
        # Filter to databases that look like SC projects (have a PublicObject table)
        sc_dbs = []
        for db in dbs:
            try:
                conn2 = pymysql.connect(host=host, user=user, password=password,
                                        database=db, connect_timeout=3)
                cur2 = conn2.cursor()
                cur2.execute("SHOW TABLES LIKE 'PublicObject'")
                if cur2.fetchone():
                    sc_dbs.append(db)
                conn2.close()
            except Exception:
                pass
        return sc_dbs
    except Exception:
        return []


# ─────────────────────────────────── helpers ─────────────────────────────────

def _sanitize(name: str) -> str:
    """Convert a project name to a safe MySQL identifier."""
    s = re.sub(r"[^a-zA-Z0-9_]", "_", name.strip())
    if s and s[0].isdigit():
        s = "p_" + s
    return s[:63] or "project"


def _parse_mysql_url(url: str):
    try:
        rest = url.removeprefix("mysql://")
        userpass, hostdb = rest.split("@", 1)
        user, password = userpass.split(":", 1)
        host, database = hostdb.split("/", 1)
        return host, user, password, database
    except Exception:
        return None, None, None, None
