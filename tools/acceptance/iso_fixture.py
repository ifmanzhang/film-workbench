"""Actual ISO lifecycle checks using only the bounded owned disc copy."""
from dataclasses import asdict
from pathlib import Path

from .support import Unavailable


def run(a, copy_root):
    from src.services.mpls_parser import find_playlists
    from src.services.iso_mounter import mounted_iso, mount_iso, unmount_iso, _mounted_drive_letter, IsoMountError

    copy_root = Path(copy_root).resolve(strict=True)
    assert copy_root.is_relative_to(a.root) and copy_root != a.root
    playlists = find_playlists(copy_root)
    assert playlists and all(0 < p.duration_sec <= 15 for p in playlists)
    files = sorted(p for p in copy_root.rglob("*") if p.is_file())
    assert all(p.resolve().is_relative_to(copy_root) for p in files)
    total = sum(p.stat().st_size for p in files)
    assert total < 34 * 1024**2
    image = a.root / "bounded-disc.iso"

    def author():
        try:
            import pycdlib
        except ImportError as exc:
            raise Unavailable("pycdlib==1.20.0 is required to author the small ISO fixture") from exc
        disc = pycdlib.PyCdlib()
        disc.new(interchange_level=3, joliet=3, udf="2.60", vol_ident="FILM_TEST")
        try:
            for path in sorted((p for p in copy_root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts)):
                rel = "/" + path.relative_to(copy_root).as_posix()
                disc.add_directory(iso_path=rel.upper(), joliet_path=rel, udf_path=rel)
            for index, path in enumerate(files):
                rel = "/" + path.relative_to(copy_root).as_posix()
                iso_name = "/" + path.parent.relative_to(copy_root).as_posix().upper() + f"/F{index:07}.BIN;1"
                disc.add_file(str(path), iso_path=iso_name, joliet_path=rel, udf_path=rel)
            disc.write(str(image))
        finally:
            disc.close()
        return {"image_bytes": image.stat().st_size, "source_bytes": total}
    a.case("iso_small.author_bounded_disc", author)

    if a.results[-1]["status"] == "passed":
        def own_mount():
            assert _mounted_drive_letter(image) is None
            with mounted_iso(image) as session:
                assert session.owned
                assert {p.name for p in find_playlists(session.bdmv_root)} == {p.name for p in playlists}
            assert _mounted_drive_letter(image) is None
            return {"playlists_read": True, "owned_mount_released": True}
        a.case("iso_small.mount_read_and_release", own_mount)

        def existing_mount():
            drive = mount_iso(image)
            try:
                with mounted_iso(image) as session:
                    assert not session.owned and session.drive_letter == drive
                assert _mounted_drive_letter(image) == drive
            finally:
                unmount_iso(image)
            return {"preexisting_mount_preserved": True}
        a.case("iso_small.preserve_existing_mount", existing_mount)

        for playlist in playlists:
            def remux(playlist=playlist):
                params = {"bdmv_dir": str(copy_root), "iso_path": str(image), "selected_playlist": asdict(playlist)}
                row, info = a.run_job(a.fixtures["base"], "remux_bluray", params)
                assert abs(float(info["format"]["duration"]) - playlist.duration_sec) < .5
                assert a.frames(Path(row["output_path"]))
                assert _mounted_drive_letter(image) is None
                return {"duration": playlist.duration_sec, "playitems": playlist.clip_count, "decoded": True}
            a.case("iso_small.remux_" + playlist.name, remux)

        def cleanup_mount():
            attached = _mounted_drive_letter(image)
            if attached is not None:
                unmount_iso(image)
            assert attached is None, "An earlier ISO operation leaked its owned mount"
            return {"no_test_mount_remains": True}
        a.case("iso_small.no_mount_remains", cleanup_mount)

    def malformed():
        invalid = a.root / "invalid.iso"
        invalid.write_bytes(b"not an ISO")
        try:
            with mounted_iso(invalid):
                raise AssertionError("Invalid ISO mounted successfully")
        except IsoMountError:
            return {"invalid_image_rejected": True}
    a.case("iso_small.invalid_image_error", malformed)
