"""Allowlisted diagnostics: no media names, paths, commands, logs or secrets."""
import json
import platform
from dataclasses import asdict
from importlib.metadata import PackageNotFoundError, version

from src.services.processing_plan import CONFIG_VERSION


def build_diagnostics(conn, tool_status=None):
    packages = {}
    for name in ("PyQt6", "pymediainfo", "pysubs2", "requests"):
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = None
    tools = {} if tool_status is None else {key: value for key, value in asdict(tool_status).items() if type(value) is bool}
    job_states = ("pending", "running", "done", "error", "cancelled")
    return {
        "diagnostics_version": 1,
        "system": {"os": platform.system(), "release": platform.release(), "architecture": platform.machine(), "python": platform.python_version()},
        "packages": packages, "capabilities": tools,
        "schema_version": conn.execute("SELECT max(version) FROM schema_migrations").fetchone()[0],
        "configuration_version": CONFIG_VERSION,
        "library": {"media_count": conn.execute("SELECT count(*) FROM media_files").fetchone()[0],
                    "preset_count": conn.execute("SELECT count(*) FROM presets").fetchone()[0]},
        "jobs": {state: conn.execute("SELECT count(*) FROM processing_jobs WHERE status=?", (state,)).fetchone()[0] for state in job_states},
    }


def export_diagnostics(conn, target, tool_status=None):
    from pathlib import Path
    Path(target).write_text(json.dumps(build_diagnostics(conn, tool_status), indent=2, ensure_ascii=True), encoding="utf-8")
