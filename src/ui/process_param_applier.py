"""Apply saved process preset parameters to a ProcessDialog widget tree."""
from __future__ import annotations

from pathlib import Path
import copy
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QListWidgetItem, QSpinBox

from src.services.bluray_source import source_path_from_params
from src.services.language_codes import LANG_DISPLAY_NAMES, lang_matches


def _set_section_active(section: Any, active: bool) -> None:
    checkbox = getattr(section, "_check", None)
    if checkbox is not None:
        checkbox.setChecked(active)


def _set_combo_data(combo: Any, value: Any) -> None:
    index = combo.findData(value)
    if index >= 0:
        combo.setCurrentIndex(index)


def _restore_language_choice(combo: Any, language: str) -> None:
    index = combo.findData(language)
    if index >= 0:
        combo.setCurrentIndex(index)
        return
    available = combo.property("availableLanguages") or []
    if any(lang_matches(language, item) for item in available):
        name = LANG_DISPLAY_NAMES.get(language, language)
        label = f"{name} ({language})"
    else:
        label = f"{language}（当前选中文件无此轨）"
    combo.addItem(label, language)
    combo.setCurrentIndex(combo.count() - 1)


def _set_numeric_value(widget: Any, value: Any) -> None:
    """Restore legacy numeric values using the target control's precision."""
    if isinstance(widget, QSpinBox):
        value = int(round(float(value)))
    widget.setValue(value)


def _apply_subtitle_params(ui: Any, params: dict[str, Any]) -> None:
    ui._subtitle_overrides = copy.deepcopy(params.get("subtitle_overrides", {}))
    ui._embedded_subtitle_timing = copy.deepcopy(params.get("embedded_subtitle_timing", {}))
    if hasattr(ui, "_refresh_embedded_status"):
        ui._refresh_embedded_status()
    _set_combo_data(ui._sub_mode, params.get("mode", "soft"))
    ui._sub_lang_edit.setText(params.get("subtitle_default_lang", "und"))
    ui._sub_folder_edit.setText(params.get("subtitle_folder", ""))
    if hasattr(ui, "_sub_offset"):
        timing = params.get("subtitle_timing") or {}
        ui._sub_offset.setValue(timing.get("offset_ms", 0))
        ui._sub_fps_in.setText(timing.get("fps_in", ""))
        ui._sub_fps_out.setText(timing.get("fps_out", ""))
        ui._sub_anchor_timing = copy.deepcopy(timing) if "anchors" in timing else None

    source_path = source_path_from_params(params)
    ui._bdmv_dir_edit.setText(source_path or "")

    ui._sub_list.clear()
    if "tracks" not in params:
        return
    for track in params.get("tracks") or []:
        path = (track.get("path") or "").strip()
        if not path:
            continue
        language = track.get("language") or "und"
        item = QListWidgetItem(f"{Path(path).name}  [{language}]")
        item.setData(Qt.ItemDataRole.UserRole, path)
        item.setData(Qt.ItemDataRole.UserRole + 1, language)
        item.setData(Qt.ItemDataRole.UserRole + 2, {
            key: track[key] for key in ("track_name", "is_default", "is_forced", "encoding", "timing", "calibration_fingerprint") if key in track
        })
        ui._sub_list.addItem(item)


def _apply_denoise_params(ui: Any, values: dict[str, Any]) -> None:
    value_widgets = {
        "ls": (ui._dn_ls,),
        "cs": (ui._dn_cs,),
        "lt": (ui._dn_lt,),
        "ct": (ui._dn_ct,),
        "s": (ui._dn_opencl_s, ui._dn_knlm_s),
        "p": (ui._dn_opencl_p,),
        "pc": (ui._dn_opencl_pc,),
        "r": (ui._dn_opencl_r,),
        "rc": (ui._dn_opencl_rc,),
        "sigma": (ui._dn_bm3d_ffmpeg_sigma, ui._dn_vbm3d_sigma),
        "sigma_uv": (ui._dn_vbm3d_sigma_uv, ui._dn_bm3d_sigma_uv),
        "radius": (ui._dn_vbm3d_radius,),
        "bm_range": (ui._dn_vbm3d_bm_range, ui._dn_bm3d_bm_range),
        "ps_num": (ui._dn_vbm3d_ps_num,),
        "ps_range": (ui._dn_vbm3d_ps_range,),
        "device_id": (ui._dn_vbm3d_device_id, ui._dn_knlm_device_id),
        "h": (ui._dn_knlm_h,),
        "d": (ui._dn_knlm_d,),
        "a": (ui._dn_knlm_a,),
        "wref": (ui._dn_knlm_wref,),
        "level": (ui._dn_mv_level,),
        "thsad": (ui._dn_mv_thsad,),
        "overlap": (ui._dn_mv_overlap,),
        "thscd1": (ui._dn_mv_thscd1,),
        "thscd2": (ui._dn_mv_thscd2,),
        "sigma_y": (ui._dn_bm3d_sigma_y,),
        "block_step": (ui._dn_bm3d_block_step,),
        "group_size": (ui._dn_bm3d_group_size,),
    }
    for key, widgets in value_widgets.items():
        if key in values:
            for widget in widgets:
                _set_numeric_value(widget, values[key])

    if "thsadc" in values:
        _set_numeric_value(ui._dn_mv_thsadc, values["thsadc"] or 0)
    if "chroma" in values:
        ui._dn_vbm3d_chroma.setChecked(bool(values["chroma"]))
    if "fast" in values:
        ui._dn_vbm3d_fast.setChecked(bool(values["fast"]))

    combo_widgets = {
        "bstep": (ui._dn_bm3d_ffmpeg_bstep,),
        "block": (ui._dn_bm3d_ffmpeg_block,),
        "block_size": (ui._dn_vbm3d_block_size, ui._dn_bm3d_block_size),
        "channels": (ui._dn_knlm_channels,),
        "wmode": (ui._dn_knlm_wmode,),
        "blksize": (ui._dn_mv_blksize,),
        "pel": (ui._dn_mv_pel,),
        "search": (ui._dn_mv_search,),
        "profile": (ui._dn_bm3d_profile,),
    }
    for key, combos in combo_widgets.items():
        if key in values:
            for combo in combos:
                _set_combo_data(combo, values[key])


def _apply_resolution(ui: Any, resolution: str) -> None:
    parts = resolution.split(":")
    width = int(parts[0]) if parts[0] != "-2" else -2
    height = int(parts[1]) if parts[1] != "-2" else -2
    ui._ds_w_auto.setChecked(width == -2)
    ui._ds_h_auto.setChecked(height == -2)
    if width != -2:
        ui._ds_w.setValue(width)
    if height != -2:
        ui._ds_h.setValue(height)


def apply_process_params(ui: Any, params: dict[str, Any]) -> None:
    """Restore a process preset while preserving ProcessDialog signal behavior."""
    ui._explicit_fields = set(params)
    ui._preset_extras = {key: copy.deepcopy(params[key]) for key in (
        "config_version", "feature_tags", "output_dir") if key in params}
    _set_section_active(ui._sec_remux, any(key in params for key in (
        "keep_subtitles", "keep_attachments", "keep_chapters", "track_rules", "audio_mode", "require_subtitles",
    )))
    ui._out_stem_edit.setText(params.get("output_stem", ""))
    for key, control in (
        ("keep_subtitles", ui._remux_keep_subs),
        ("keep_attachments", ui._remux_keep_attach),
        ("keep_chapters", ui._remux_keep_chapters),
    ):
        control.setChecked(bool(params.get(key, True)))
    _set_section_active(
        ui._sec_bluray, "bdmv_dir" in params or "iso_path" in params
    )
    _set_section_active(ui._sec_encoder, "codec" in params)
    _set_section_active(ui._sec_denoise, "algo" in params)
    _set_section_active(ui._sec_downsample, "resolution" in params)
    _set_section_active(
        ui._sec_subtitle, any(key in params for key in ("tracks", "subtitle_folder", "subtitle_overrides", "embedded_subtitle_timing"))
    )
    default_tracks = getattr(ui, "_sec_default_tracks", None)
    if default_tracks is not None:
        _set_section_active(
            default_tracks,
            "default_audio_lang" in params or "default_subtitle_lang" in params,
        )

    if "default_audio_lang" in params:
        _restore_language_choice(ui._default_audio_combo, params["default_audio_lang"])
    if "default_subtitle_lang" in params:
        _restore_language_choice(
            ui._default_sub_combo, params["default_subtitle_lang"]
        )

    _apply_subtitle_params(ui, params)
    ui._selected_playlist = copy.deepcopy(params.get("selected_playlist"))
    if hasattr(ui, "_playlist_label"):
        ui._playlist_label.setText(Path(ui._selected_playlist["playlist_path"]).name if ui._selected_playlist else "未选择播放列表")
    if hasattr(ui, "set_track_rules"):
        ui.set_track_rules(params.get("track_rules", []))
        _set_combo_data(ui._audio_mode, params.get("audio_mode", "copy"))
        _set_combo_data(ui._hdr_mode, params.get("hdr_mode", "preserve"))
        ui._require_subtitles.setChecked(params.get("require_subtitles", False))
        ui._only_downscale.setChecked(params.get("only_downscale", False))
    _set_combo_data(ui._codec_combo, params.get("codec", "hevc_nvenc"))
    if "cq" in params:
        ui._cq_spin.setValue(params["cq"])

    if "algo" in params:
        _set_combo_data(ui._denoise_combo, params["algo"])
    _apply_denoise_params(ui, params.get("params", {}))

    _apply_resolution(ui, params.get("resolution", "1920:1080"))
    if "use_gpu_scale" in params:
        ui._ds_use_gpu_scale.setChecked(params["use_gpu_scale"])
    ui._refresh_output_mode_state()
