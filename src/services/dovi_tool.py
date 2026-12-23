"""Pinned optional Dolby Vision dependency, installed outside the media library."""
import os
from pathlib import Path

VERSION = "2.3.3"
WINDOWS_URL = f"https://github.com/quietvoid/dovi_tool/releases/download/{VERSION}/dovi_tool-{VERSION}-x86_64-pc-windows-msvc.zip"
WINDOWS_SHA256 = "37ae198f2a535c910befad39fc09c21cded76bf3ef2d5459d542e58c2c158311"


def installed_path():
    root = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share"))
    return root / "Film/tools" / f"dovi_tool-{VERSION}" / "dovi_tool.exe"
