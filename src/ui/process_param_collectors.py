"""Collect process preset parameters from the ProcessDialog widget tree."""
from __future__ import annotations

from pathlib import Path
import copy
from typing import Any

from src.services.bluray_source import bluray_source_params
from src.ui.process_modes import is_default_tracks_only

try:
    from PyQt6.QtCore import Qt
    USER_ROLE = Qt.ItemDataRole.UserRole
except ModuleNotFoundError as exc:
    if exc.name not in {"PyQt6", "PyQt6.QtCore"}:
        raise
    USER_ROLE = 256


def collect_output_settings(ui: Any) -> dict[str, str]:
    """Return output settings without persisting empty fallback values."""
    stem = ui._out_stem_edit.text().strip()
    return {"output_stem": stem} if stem else {}


def _is_in_place_only_operation(ui: Any) -> bool:
    helper = getattr(ui, "_is_in_place_only_operation", None)
    if callable(helper):
        return bool(helper())
    return is_default_tracks_only(ui)


def collect_denoise_params(ui: Any) -> dict[str, Any]:
    """Collect denoise method parameters from the active denoise page."""
    algo = ui._denoise_combo.currentData()
    if algo == "hqdn3d":
        return {"ls": ui._dn_ls.value(), "cs": ui._dn_cs.value(),
                "lt": ui._dn_lt.value(), "ct": ui._dn_ct.value()}
    if algo == "nlmeans_opencl":
        return {"s":  ui._dn_opencl_s.value(),
                "p":  ui._dn_opencl_p.value(),
                "pc": ui._dn_opencl_pc.value(),
                "r":  ui._dn_opencl_r.value(),
                "rc": ui._dn_opencl_rc.value()}
    if algo == "vbm3d":
        return {"sigma": ui._dn_vbm3d_sigma.value(),
                "sigma_uv": ui._dn_vbm3d_sigma_uv.value(),
                "radius": ui._dn_vbm3d_radius.value(),
                "block_size": ui._dn_vbm3d_block_size.currentData(),
                "bm_range": ui._dn_vbm3d_bm_range.value(),
                "ps_num": ui._dn_vbm3d_ps_num.value(),
                "ps_range": ui._dn_vbm3d_ps_range.value(),
                "chroma": ui._dn_vbm3d_chroma.isChecked(),
                "fast": ui._dn_vbm3d_fast.isChecked(),
                "device_id": ui._dn_vbm3d_device_id.value()}
    if algo == "knlm_cl":
        return {"h": ui._dn_knlm_h.value(),
                "d": ui._dn_knlm_d.value(),
                "a": ui._dn_knlm_a.value(),
                "s": ui._dn_knlm_s.value(),
                "channels": ui._dn_knlm_channels.currentData(),
                "wmode": ui._dn_knlm_wmode.currentData(),
                "wref": ui._dn_knlm_wref.value(),
                "device_id": ui._dn_knlm_device_id.value()}
    if algo == "mvtools":
        thsadc_raw = ui._dn_mv_thsadc.value()
        return {"level": ui._dn_mv_level.value(),
                "thsad": ui._dn_mv_thsad.value(),
                "thsadc": thsadc_raw if thsadc_raw > 0 else None,
                "blksize": ui._dn_mv_blksize.currentData(),
                "pel": ui._dn_mv_pel.currentData(),
                "overlap": ui._dn_mv_overlap.value(),
                "search": ui._dn_mv_search.currentData(),
                "thscd1": ui._dn_mv_thscd1.value(),
                "thscd2": ui._dn_mv_thscd2.value()}
    if algo in ("bm3d_basic", "bm3d_final"):
        return {"sigma": ui._dn_bm3d_ffmpeg_sigma.value(),
                "block": ui._dn_bm3d_ffmpeg_block.currentData(),
                "bstep": ui._dn_bm3d_ffmpeg_bstep.currentData()}
    if algo == "bm3d":
        return {"sigma_y": ui._dn_bm3d_sigma_y.value(),
                "sigma_uv": ui._dn_bm3d_sigma_uv.value(),
                "profile": ui._dn_bm3d_profile.currentData(),
                "block_size": ui._dn_bm3d_block_size.currentData(),
                "block_step": ui._dn_bm3d_block_step.currentData(),
                "group_size": ui._dn_bm3d_group_size.currentData(),
                "bm_range": ui._dn_bm3d_bm_range.value()}
    return {}


def collect_process_params(ui: Any) -> dict[str, Any]:
    """Collect params from all active ProcessDialog sections."""
    p: dict[str, Any] = (
        {} if _is_in_place_only_operation(ui) else {**collect_output_settings(ui)}
    )
    p.update(copy.deepcopy(getattr(ui, "_preset_extras", {})))
    explicit = getattr(ui, "_explicit_fields", set())
    if not _is_in_place_only_operation(ui) and hasattr(ui, "_hdr_mode"):
        hdr_mode = ui._hdr_mode.currentData()
        if hdr_mode != "preserve" or "hdr_mode" in explicit:
            p["hdr_mode"] = hdr_mode

    if ui._sec_remux.is_active():
        p.update({
            "keep_subtitles": ui._remux_keep_subs.isChecked(),
            "keep_attachments": ui._remux_keep_attach.isChecked(),
            "keep_chapters": ui._remux_keep_chapters.isChecked(),
        })
        if getattr(ui, "_track_rules", None):
            p["track_rules"] = copy.deepcopy(ui._track_rules)
        if hasattr(ui, "_audio_mode"):
            if ui._audio_mode.currentData() != "copy" or "audio_mode" in explicit:
                p["audio_mode"] = ui._audio_mode.currentData()
            if ui._require_subtitles.isChecked() or "require_subtitles" in explicit:
                p["require_subtitles"] = ui._require_subtitles.isChecked()

    if ui._sec_bluray.is_active():
        p.update(bluray_source_params(ui._bdmv_dir_edit.text()))
        if getattr(ui, "_selected_playlist", None):
            p["selected_playlist"] = copy.deepcopy(ui._selected_playlist)

    if ui._sec_encoder.is_active():
        p["codec"] = ui._codec_combo.currentData()
        p["cq"] = ui._cq_spin.value()

    if ui._sec_denoise.is_active():
        p["algo"] = ui._denoise_combo.currentData()
        p["params"] = collect_denoise_params(ui)

    if ui._sec_downsample.is_active():
        w = ui._ds_w.value() if not ui._ds_w_auto.isChecked() else -2
        h = ui._ds_h.value() if not ui._ds_h_auto.isChecked() else -2
        if w > 0 and w % 2:
            w += 1
        if h > 0 and h % 2:
            h += 1
        p["resolution"] = f"{w}:{h}"
        p["use_gpu_scale"] = ui._ds_use_gpu_scale.isChecked()
        if hasattr(ui, "_only_downscale") and (ui._only_downscale.isChecked() or "only_downscale" in explicit):
            p["only_downscale"] = ui._only_downscale.isChecked()

    if ui._sec_subtitle.is_active():
        default_lang = ui._sub_lang_edit.text().strip() or "und"
        tracks = []
        for i in range(ui._sub_list.count()):
            item = ui._sub_list.item(i)
            path = item.data(USER_ROLE)
            lang = item.data(USER_ROLE + 1) or default_lang
            tracks.append({
                **(item.data(USER_ROLE + 2) or {}),
                "path": path,
                "language": lang,
                "track_name": (item.data(USER_ROLE + 2) or {}).get("track_name", Path(path).stem),
            })
        p["mode"] = ui._sub_mode.currentData()
        p["tracks"] = tracks
        p["subtitle_default_lang"] = default_lang
        folder = ui._sub_folder_edit.text().strip()
        if folder:
            p["subtitle_folder"] = folder
        if getattr(ui, "_subtitle_overrides", None):
            p["subtitle_overrides"] = copy.deepcopy(ui._subtitle_overrides)
        if getattr(ui, "_embedded_subtitle_timing", None):
            p["embedded_subtitle_timing"] = copy.deepcopy(ui._embedded_subtitle_timing)
        if hasattr(ui, "_sub_offset"):
            timing = {}
            if ui._sub_offset.value():
                timing["offset_ms"] = ui._sub_offset.value()
            for key, widget in (("fps_in", ui._sub_fps_in), ("fps_out", ui._sub_fps_out)):
                if widget.text().strip():
                    timing[key] = widget.text().strip()
            if timing or "subtitle_timing" in explicit:
                p["subtitle_timing"] = timing or copy.deepcopy(getattr(ui, "_sub_anchor_timing", None)) or {}

    if (getattr(ui, "_sec_default_tracks", None)
            and ui._sec_default_tracks.is_active()):
        al = (ui._default_audio_combo.currentData() or "").strip()
        sl = (ui._default_sub_combo.currentData() or "").strip()
        if al:
            p["default_audio_lang"] = al
        if sl:
            p["default_subtitle_lang"] = sl

    return p
