from __future__ import annotations
import re
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from src.services.subprocess_runner import CommandCancelled, run_command

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


class IsoMountError(RuntimeError):
    pass


class IsoMountCancelled(IsoMountError):
    """Raised after an in-progress ISO operation is cancelled."""


@dataclass(frozen=True)
class IsoMountSession:
    image_path: Path
    drive_letter: str
    owned: bool

    @property
    def bdmv_root(self) -> str:
        return f"{self.drive_letter}:\\"


def _quote_ps_path(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def _run_powershell(
    script: str,
    timeout: float,
    cancel_cb: Callable[[], bool] | None = None,
) -> subprocess.CompletedProcess:
    if sys.platform != "win32":
        raise IsoMountError("ISO 挂载仅支持 Windows。")
    try:
        return run_command(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            text=True,
            timeout=timeout,
            creationflags=_NO_WINDOW,
            cancel_cb=cancel_cb,
            cancel_message="ISO 操作已取消",
        )
    except CommandCancelled as exc:
        raise IsoMountCancelled(str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise IsoMountError("PowerShell 操作超时。") from exc
    except OSError as exc:
        raise IsoMountError(f"无法启动 PowerShell：{exc}") from exc


def _error_detail(result: subprocess.CompletedProcess) -> str:
    return (result.stderr or result.stdout or "未知错误").strip()[:300]


def _rollback_mount(iso_path: Path) -> None:
    try:
        unmount_iso(iso_path)
    except Exception:
        pass


def _mounted_drive_letter(
    iso_path: Path,
    cancel_cb: Callable[[], bool] | None = None,
) -> str | None:
    quoted = _quote_ps_path(iso_path)
    result = _run_powershell(
        f"$image = Get-DiskImage -ImagePath {quoted} -ErrorAction SilentlyContinue; "
        "if ($null -ne $image -and $image.Attached) { "
        "($image | Get-Volume -ErrorAction Stop).DriveLetter }",
        timeout=15,
        cancel_cb=cancel_cb,
    )
    if result.returncode != 0:
        raise IsoMountError(f"无法检查 ISO 挂载状态：{_error_detail(result)}")

    drive_letter = (result.stdout or "").strip()
    if not drive_letter:
        return None
    if not re.fullmatch(r"[A-Za-z]", drive_letter):
        raise IsoMountError(f"ISO 挂载状态返回了无效盘符：{drive_letter}")
    return drive_letter.upper()


def mount_iso(
    iso_path: str | Path,
    cancel_cb: Callable[[], bool] | None = None,
) -> str:
    """Mount an ISO image using Windows PowerShell Mount-DiskImage.

    Returns the drive letter (e.g. "E") of the mounted volume.

    NOTE: Only works on Windows. Only supports unencrypted ISOs.
    Commercial Blu-ray discs with AACS/BD+ encryption are NOT supported.
    """
    iso_path = Path(iso_path).resolve()
    if not iso_path.is_file():
        raise IsoMountError(f"ISO 文件不存在：{iso_path}")

    # Mount
    try:
        result = _run_powershell(
            f"Mount-DiskImage -ImagePath {_quote_ps_path(iso_path)} -ErrorAction Stop",
            timeout=30,
            cancel_cb=cancel_cb,
        )
    except IsoMountCancelled:
        # The OS operation may have completed just before PowerShell was
        # terminated. A best-effort dismount prevents an orphaned mount.
        _rollback_mount(iso_path)
        raise
    except IsoMountError as exc:
        # A timeout has the same ambiguous outcome: the OS may have completed
        # the mount while the client stopped waiting for PowerShell.
        if isinstance(exc.__cause__, subprocess.TimeoutExpired):
            _rollback_mount(iso_path)
        raise
    if result.returncode != 0:
        raise IsoMountError(f"挂载失败：{_error_detail(result)}")

    try:
        drive_letter = _mounted_drive_letter(iso_path, cancel_cb=cancel_cb)
        if drive_letter is None:
            raise IsoMountError("ISO 已挂载但无法获取有效盘符。")
        return drive_letter
    except BaseException:
        # Once Mount-DiskImage succeeds, every later failure must relinquish
        # the resource. Keep the lookup failure as the primary exception.
        _rollback_mount(iso_path)
        raise


def unmount_iso(iso_path: str | Path) -> None:
    """Unmount a previously mounted ISO image."""
    iso_path = Path(iso_path).resolve()
    result = _run_powershell(
        f"Dismount-DiskImage -ImagePath {_quote_ps_path(iso_path)} -ErrorAction Stop",
        timeout=30,
    )
    if result.returncode != 0:
        raise IsoMountError(f"卸载失败：{_error_detail(result)}")


def acquire_iso(
    iso_path: str | Path,
    cancel_cb: Callable[[], bool] | None = None,
) -> IsoMountSession:
    """Reuse an existing mount or create a mount owned by this application."""
    image_path = Path(iso_path).resolve()
    if not image_path.is_file():
        raise IsoMountError(f"ISO 文件不存在：{image_path}")

    existing_drive = _mounted_drive_letter(image_path, cancel_cb=cancel_cb)
    if existing_drive is not None:
        return IsoMountSession(image_path, existing_drive, owned=False)

    return IsoMountSession(
        image_path,
        mount_iso(image_path, cancel_cb=cancel_cb),
        owned=True,
    )


@contextmanager
def mounted_iso(
    iso_path: str | Path,
    cancel_cb: Callable[[], bool] | None = None,
) -> Iterator[IsoMountSession]:
    """Yield an ISO mount and release it only when this call created it."""
    session = acquire_iso(iso_path, cancel_cb=cancel_cb)
    try:
        yield session
    except BaseException:
        if session.owned:
            try:
                unmount_iso(session.image_path)
            except Exception:
                pass
        raise
    else:
        if session.owned:
            unmount_iso(session.image_path)
