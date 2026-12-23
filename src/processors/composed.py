"""One picture encode followed by a cancellable, lossless track mux."""
from __future__ import annotations

import tempfile
from pathlib import Path

from src.processors.base import BaseProcessor
from src.processors.planned import prepare
from src.services.media_probe import ffprobe_for, probe_media
from src.services.track_plan import mux_command, resolve_tracks


def needs_mux(plan) -> bool:
    p = plan.parameters()
    return bool((plan.operation == "subtitle" and p.get("mode", "soft") == "soft" and not plan.reencode)
                or p.get("embedded_subtitle_timing") or p.get("track_rules") or p.get("default_audio_lang") or p.get("default_subtitle_lang")
                or p.get("audio_mode", "copy") != "copy"
                or (p.get("mode", "soft") == "soft" and p.get("tracks"))
                or (plan.reencode and any(p.get(k) is False for k in ("keep_subtitles", "keep_attachments", "keep_chapters")))
                or (plan.operation == "remux_bluray" and any(k in p for k in ("tracks", "keep_subtitles", "keep_attachments", "keep_chapters"))))


class ComposedProcessor(BaseProcessor):
    def __init__(self, inner, plan, input_path: str):
        super().__init__()
        self.inner = inner
        self.processing_plan = plan
        self.input_path = input_path
        self.output_path = ""
        self._mux_source = ""
        self._mux_info = None
        self._mux_params = None
        self._sub_replacements = {}

    def build_cmd(self):
        if self._mux_info is None:
            return self.inner.build_cmd()
        return mux_command(self.find_tool("ffmpeg_path", "ffmpeg"), self._mux_source, self.output_path,
                           self._mux_info, self._mux_params or self.processing_plan.parameters(),
                           replacements=self._sub_replacements)

    def run(self, progress_cb=None, log_cb=None):
        prepare(self)
        p = self.processing_plan.parameters()
        if getattr(self, "_source_info", None):
            resolve_tracks(self._source_info, p)
        self._raise_if_cancelled()
        with tempfile.TemporaryDirectory(prefix="film_chain_", dir=Path(self.output_path).parent) as directory:
            inner = self.inner
            for key in ("preview_start", "preview_duration", "preview_seek_mode"):
                setattr(inner, key, getattr(self, key))
            inner.output_path = str(Path(directory) / "picture.mkv")
            try:
                if self.processing_plan.reencode or self.processing_plan.operation == "remux_bluray" or self.preview_start >= 0:
                    inner._in_composition = True
                    inner.run(progress_cb=(lambda v: progress_cb(v * .9)) if progress_cb else None, log_cb=log_cb)
                    for key in ("_clip_start", "_clip_duration"):
                        if hasattr(inner, key):
                            setattr(self, key, getattr(inner, key))
                    self._mux_source = inner.output_path
                else:
                    self._mux_source = self.input_path
                self._raise_if_cancelled()
                info = probe_media(self._mux_source, ffprobe_for(self.find_tool("ffmpeg_path", "ffmpeg")),
                                   cancel_cb=lambda: self._cancelled, cached=False)
                # Re-encoded intermediates retain original type-relative indices.
                # Resolve rules against the original source while using clip duration.
                self._mux_info = dict(getattr(self, "_source_info", info))
                self._mux_info["format"] = info["format"]
                if not getattr(self, "_source_info", None):
                    self._source_info = info
                self._prepare_subtitles(directory, info, log_cb)
                self._run_command(self.build_cmd(), None, log_cb)
                if progress_cb:
                    progress_cb(100)
            finally:
                inner.cleanup()

    def _prepare_subtitles(self, directory, info, log_cb):
        from src.services.subtitle_timing import crop_subtitle, timing_for_track
        from src.services.processing_plan import compile_plan
        params = self.processing_plan.parameters()
        from src.services.file_fingerprint import ensure_auxiliary_sources_unchanged
        ensure_auxiliary_sources_unchanged(params)
        duration = float(info.get("format", {}).get("duration") or 0)
        if self.preview_start >= 0:
            duration = min(duration, getattr(self, "_clip_duration", self.preview_duration))
        self._mux_info["format"] = {**info.get("format", {}), "duration": str(duration)}
        root = Path(directory)
        if params.get("mode", "soft") == "soft":
            tracks = []
            for index, sub in enumerate(params.get("tracks", [])):
                self._raise_if_cancelled()
                path = crop_subtitle(sub["path"], root / f"external-{index}{Path(sub['path']).suffix}",
                                     max(0, getattr(self, "_clip_start", self.preview_start)), duration, timing_for_track(params, sub),
                                     sub.get("encoding", "auto"))
                if path:
                    tracks.append({**sub, "path": path, "encoding": "utf-8" if path != sub["path"] else sub.get("encoding", "auto")})
                    tracks[-1].pop("timing", None)
                    tracks[-1].pop("calibration_fingerprint", None)
                elif log_cb:
                    log_cb("Subtitle omitted: no events inside the exported interval")
            params["tracks"] = tracks
        # The validation plan describes the already-transformed temporary tracks.
        params.pop("subtitle_timing", None)
        from src.services.embedded_subtitles import adjustments_for
        records = adjustments_for(params, self.input_path, self._source_info)
        if self.preview_start >= 0:
            from src.processors.planned import clip_subtitle_replacements
            self._sub_replacements = clip_subtitle_replacements(self, self._mux_source, info, root, duration,
                                                               skip_indices={r["stream_index"] for r in records})
        self._prepare_embedded(records, params, root, duration, log_cb)
        params.pop("embedded_subtitle_timing", None)
        self._mux_params = params
        self._validation_plan = compile_plan(self.processing_plan.operation, params)

    def _prepare_embedded(self, records, params, root, duration, log_cb):
        from src.services.embedded_subtitles import TEXT_CODECS, extraction_command
        from src.services.subtitle_timing import crop_subtitle, parse_timing
        by_index = {t["index"]: t for t in resolve_tracks(self._source_info, params) if not t.get("external")}
        rules = {r["stream_index"]: r for r in params.get("track_rules", [])}
        for record in records:
            self._raise_if_cancelled()
            index = record["stream_index"]
            suffix = TEXT_CODECS[record["codec_name"]]
            extracted = root / f"calibration-{index}{suffix}"
            self._run_command(extraction_command(self.find_tool("ffmpeg_path", "ffmpeg"), self.input_path, index, extracted), None, log_cb)
            from src.services.file_fingerprint import ensure_input_unchanged
            ensure_input_unchanged(self.input_path, *record["source_fingerprint"])
            path = crop_subtitle(str(extracted), root / f"calibrated-{index}{suffix}",
                                 max(0, getattr(self, "_clip_start", self.preview_start)), duration,
                                 parse_timing(record["timing"]), "utf-8")
            rule = rules.setdefault(index, {"stream_index": index})
            rule.update(codec_type="subtitle", codec_name=record["codec_name"])
            if path:
                self._sub_replacements[by_index[index]["map"]] = path
            else:
                rule["keep"] = False
                if log_cb:
                    log_cb(f"Calibrated subtitle {index} omitted: no events inside the exported interval")
        if records:
            params["track_rules"] = list(rules.values())

    def cancel(self):
        super().cancel()
        self.inner.cancel()

    def cleanup(self):
        self.inner.cleanup()
