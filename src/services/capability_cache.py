"""Short-lived capability snapshots invalidated by executable/plugin changes."""
import hashlib
import json
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path

from src.services.tool_finder import ToolStatus, _find_tool

CACHE_VERSION = 1
MAX_AGE = 4 * 3600


def capability_signature(hints):
    paths = [_find_tool(name, hint) for name, hint in zip(("ffmpeg", "mkvmerge", "mkvpropedit", "vspipe"), hints)]
    files = {Path(p).resolve() for p in paths if p}
    files.add(Path(sys.executable).resolve())
    if paths[-1]:
        parent = Path(paths[-1]).resolve().parent
        roots = {parent, parent / "plugins", parent / "plugins64", parent / "vs-plugins"}
        for variable in ("APPDATA", "LOCALAPPDATA", "ProgramFiles"):
            if os.environ.get(variable):
                base = Path(os.environ[variable]) / "VapourSynth"
                roots.update((base, base / "plugins", base / "plugins64"))
        roots.add(Path(sys.prefix) / "Lib" / "site-packages")
        for root in roots:
            if root.is_dir():
                files.add(root)
                files.update(root.glob("*.dll"))
                files.update(root.glob("*vapoursynth*.pyd"))
    signature = []
    for path in sorted(files):
        try:
            stat = path.stat()
            signature.append((str(path), stat.st_size, stat.st_mtime_ns))
        except OSError:
            signature.append((str(path), None, None))
    payload = [CACHE_VERSION, paths, signature, sys.version, os.environ.get("PATH", ""), os.environ.get("PYTHONPATH", "")]
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def encode_capabilities(status, signature, now=None):
    return json.dumps({"version": CACHE_VERSION, "signature": signature,
                       "created": time.time() if now is None else now, "status": asdict(status)})


def read_capabilities(raw, signature, now=None):
    try:
        data = json.loads(raw)
        if data["version"] != CACHE_VERSION or data["signature"] != signature:
            return None
        values = data["status"]
        defaults = asdict(ToolStatus())
        if values.keys() != defaults.keys():
            return None
        for key, default in defaults.items():
            if type(values[key]) is not type(default):
                return None
        if any(not isinstance(error, str) for error in values["errors"]):
            return None
        age = (time.time() if now is None else now) - data["created"]
        ttl = 60 if values["errors"] else MAX_AGE
        if not 0 <= age < ttl:
            return None
        return ToolStatus(**values)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
