"""通过 ``mkvpropedit`` 写入默认音轨 / 字幕轨道 flag。

不重新编码、不复制文件 — 直接 in-place 修改 MKV 容器的元数据。

预设里只保存语言代码（``default_audio_lang`` / ``default_subtitle_lang``），
具体某个文件用哪条 stream_index 作为默认由 :class:`JobDispatcher` 在 dispatch
时根据 ``media_streams`` 表里的 language 字段匹配。
"""
from __future__ import annotations

from .base import BaseProcessor
from .registry import register, BuildContext


class SetDefaultTracks(BaseProcessor):
    """In-place 修改 MKV 默认轨道 flag。

    Args:
        input_path: 要修改的 MKV 文件路径
        audio_flags: ``[(stream_index, is_default_1_or_0), …]`` — 所有音频轨
                     的 stream_index 与目标 default flag（必须覆盖所有音轨，
                     未列入的轨道不动）
        sub_flags:   字幕轨同上
    """

    output_mode = "in_place"

    def __init__(
        self,
        input_path: str,
        audio_flags: list[tuple[int, int]],
        sub_flags: list[tuple[int, int]],
    ) -> None:
        super().__init__()
        self._input_path = input_path
        self._audio_flags = audio_flags
        self._sub_flags = sub_flags

    def build_cmd(self) -> list[str]:
        if not self._audio_flags and not self._sub_flags:
            raise ValueError("未匹配到需要修改的音轨或字幕轨。")
        mkvpropedit = BaseProcessor.find_tool("mkvpropedit_path", "mkvpropedit")
        cmd = [mkvpropedit, self._input_path]
        for idx, flag in self._audio_flags:
            cmd += ["--edit", f"track:@{idx + 1}",
                    "--set", f"flag-default={flag}"]
        for idx, flag in self._sub_flags:
            cmd += ["--edit", f"track:@{idx + 1}",
                    "--set", f"flag-default={flag}"]
        return cmd

    def apply_preview(self, cmd: list[str]) -> list[str]:
        # mkvpropedit 是元数据级修改，不存在 preview 概念
        return cmd

    def _parse_progress(self, line: str):
        # mkvpropedit 没有进度，返回 None 让 JobWorker 用步骤进度
        return None

    def on_success(self, conn, job_row) -> None:
        """Mirror the in-place mkvpropedit result back into media_streams."""
        media_id = job_row["file_id"] if job_row else None
        if media_id is None:
            return
        for idx, flag in self._audio_flags:
            conn.execute(
                "UPDATE media_streams SET is_default=? "
                "WHERE media_id=? AND stream_type='audio' AND stream_index=?",
                (int(flag), media_id, idx),
            )
        for idx, flag in self._sub_flags:
            conn.execute(
                "UPDATE media_streams SET is_default=? "
                "WHERE media_id=? AND stream_type='subtitle' AND stream_index=?",
                (int(flag), media_id, idx),
            )


@register("set_default_tracks")
def _build_set_default_tracks(ctx: BuildContext) -> SetDefaultTracks:
    p = ctx.params
    audio_flags = p.get("_resolved_audio_flags") or []
    sub_flags = p.get("_resolved_sub_flags") or []
    if not audio_flags and not sub_flags:
        raise ValueError("所选文件没有匹配到目标语言轨道，未创建默认轨道任务。")
    return SetDefaultTracks(
        input_path=ctx.input_path,
        audio_flags=audio_flags,
        sub_flags=sub_flags,
    )
