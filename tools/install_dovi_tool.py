"""Install the checksum-pinned official Windows x64 dovi_tool release for Film."""
import hashlib
import io
import platform
import sys
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.services.dovi_tool import WINDOWS_SHA256, WINDOWS_URL, installed_path


def install():
    if sys.platform != "win32" or platform.machine().lower() not in ("amd64", "x86_64"):
        raise RuntimeError("This installer is for Windows x64. Install the matching official dovi_tool release on PATH.")
    with urllib.request.urlopen(WINDOWS_URL, timeout=60) as response:
        data = response.read(32 * 1024 * 1024 + 1)
    if hashlib.sha256(data).hexdigest() != WINDOWS_SHA256:
        raise RuntimeError("Official release SHA-256 mismatch; nothing was installed")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        candidates = [entry for entry in archive.infolist() if Path(entry.filename).name == "dovi_tool.exe"]
        if len(candidates) != 1 or candidates[0].file_size > 64 * 1024 * 1024:
            raise RuntimeError("Unexpected release archive")
        binary = archive.read(candidates[0])
    target = installed_path()
    if target.exists():
        if target.read_bytes() != binary:
            raise RuntimeError(f"Existing file differs; refusing to replace {target}")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(binary)
    print(f"Installed verified dovi_tool: {target}")


if __name__ == "__main__":
    install()
