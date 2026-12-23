"""任务分发与队列控制。

把以前散在 :class:`MainWindow` 里的 dispatch / start / pause / cancel / delete
逻辑集中到一处。窗口只负责把 UI 信号转发到本对象的方法。
"""
from __future__ import annotations

import copy
import json
from dataclasses import asdict
import sqlite3
import uuid
from pathlib import Path

from PyQt6.QtWidgets import QMessageBox, QWidget, QStatusBar

from src.core.database import (
    create_job, delete_job, get_jobs_by_status,
    get_setting, transaction, update_job_status, upsert_media_file,
)
from src.core.job_queue import JobQueue
from src.processors import build_processor, BuildContext
from src.services.bluray_source import source_path_from_params, source_media_record
from src.services.default_track_flags import resolve_default_track_flags
from src.services.file_fingerprint import fingerprint, ensure_input_unchanged
from src.services.language_codes import LANG_ALIASES, lang_matches
from src.services.output_naming import (
    resolve_output_dir as derive_output_dir,
    resolve_output_preview,
    resolve_output_stem,
)
from src.services.subtitle_params import resolve_subtitle_folder_tracks
from src.ui.process_modes import preset_params_error


class JobDispatcher:
    """协调 DB 行创建、处理器构造和 JobQueue 调度的小服务对象。

    不是 QObject，仅保留必要引用，本身没有信号。所有外部副作用（弹窗 / 状态栏
    消息 / 面板刷新）通过持有的引用完成。
    """

    def __init__(
        self,
        window: QWidget,
        conn: sqlite3.Connection,
        job_queue: JobQueue,
        job_panel,
        status_bar: QStatusBar,
    ) -> None:
        self._window = window
        self._conn = conn
        self._job_queue = job_queue
        self._job_panel = job_panel
        self._status_bar = status_bar
        self._deleting: set[int] = set()
        for signal in (job_queue.job_finished, job_queue.job_failed, job_queue.job_cancelled):
            signal.connect(self._finish_deletions)

    # ── public state ──────────────────────────────────────────────────────────

    @property
    def is_paused(self) -> bool:
        return self._job_queue.is_paused

    # ── dispatch ──────────────────────────────────────────────────────────────

    def review_batch(self, media_ids: list[int], op: str, params: dict):
        from src.processors.base import BaseProcessor
        from src.services.media_probe import ffprobe_for
        from src.ui.dialogs.preflight_dialog import PreflightDialog
        rows = [dict(row) for mid in media_ids if (row := self._conn.execute(
            "SELECT * FROM media_files WHERE id=?", (mid,)).fetchone()) is not None]
        params = copy.deepcopy(params)
        if op == "remux_bluray":
            try:
                rows = [source_media_record(params)]
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self._window, "蓝光来源", str(exc))
                return []
            if self._build_processor(op, params, rows[0]["path"], rows[0]) is None:
                return []
        if not rows:
            return []
        dialog = PreflightDialog(rows, op, params, ffprobe_for(BaseProcessor.find_tool("ffmpeg_path", "ffmpeg")),
                                 output_root=get_setting(self._conn, "output_dir") or "",
                                 mkvmerge=BaseProcessor.find_tool("mkvmerge_path", "mkvmerge"), parent=self._window)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return []
        return dialog.selected_items()

    def dispatch_batch(self, media_ids: list[int], op: str, params: dict) -> list[int]:
        items = self.review_batch(media_ids, op, params)
        batch_id, ids = uuid.uuid4().hex, []
        for item in items:
            snapshot = copy.deepcopy(item.params)
            snapshot["_batch_id"] = batch_id
            job_id = self.dispatch(item.media_id, item.operation, snapshot)
            if job_id is not None:
                ids.append(job_id)
        return ids

    def dispatch(self, media_id: int, op: str, params: dict) -> int | None:
        """新建任务快照并加入队列，由 JobQueue 决定何时开始处理。

        多集批量处理时由调用方循环调用本方法；本方法会在 dispatch 之前
        按本 media_id 重新匹配字幕（如果预设里有 ``subtitle_folder`` 字段），
        让每集用各自对应的字幕，而不是所有集共用 preset 里写死的同一份。
        """
        try:
            row = source_media_record(params) if op == "remux_bluray" else self._conn.execute(
                "SELECT * FROM media_files WHERE id=?", (media_id,)
            ).fetchone()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self._window, "蓝光来源", str(exc))
            return None
        if row is None:
            return

        input_path = row["path"]
        params = copy.deepcopy(params)
        expected = params.get("_preflight_fingerprint")
        if expected:
            try:
                ensure_input_unchanged(input_path, *expected)
            except (OSError, RuntimeError, TypeError) as exc:
                QMessageBox.warning(self._window, "来源已改变", str(exc))
                return None
        if not params.get("_subtitles_resolved"):
            try:
                params = self._inject_per_file_subtitles(params, input_path)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self._window, "字幕匹配需确认", str(exc))
                return None
        if op == "set_default_tracks":
            params = self._resolve_default_track_flags(params, row)
        output_stem = self._resolve_output_stem(params, row)

        processor = self._build_processor(op, params, input_path, row)
        if processor is None:
            return

        if getattr(processor, "output_mode", "file") != "file":
            # in-place / no-output tasks do not need output path handling.
            effective_output_dir = ""
            output_stem = ""
        elif expected or params.get("_bluray_fingerprints"):
            output = params["_job_output"]
            effective_output_dir, output_stem = output["directory"], output["stem"]
        else:
            effective_output_dir = self._resolve_output_dir(op, params, row)
            if params.get("preview_start", -1) >= 0 and effective_output_dir:
                effective_output_dir = str(Path(effective_output_dir) / "preview")
        params["_job_output"] = {"directory": effective_output_dir, "stem": output_stem}

        try:
            fp, fp_method = fingerprint(input_path)
        except Exception:
            fp, fp_method = "", ""

        job_data = {
            "file_id": media_id,
            "operation": op,
            "params": json.dumps(params, ensure_ascii=False),
            "command": self._command_snapshot(processor),
            "overwrite_mode": "keep_original",
            "input_fingerprint": fp,
            "input_fingerprint_method": fp_method,
        }
        with transaction(self._conn):
            if op == "remux_bluray":
                job_data["file_id"] = upsert_media_file(self._conn, row)
            job_id = create_job(self._conn, job_data)

        self._job_panel.add_job({
            "id": job_id,
            "operation": op,
            "status": "pending",
            "progress": 0,
            "file_path": input_path,
            "output_path": "",
            "batch_id": params.get("_batch_id"),
        })

        self._job_queue.submit(job_id, processor, effective_output_dir, output_stem)
        if self.is_paused:
            self._status_bar.showMessage(
                f"任务 #{job_id} 已加入队列，等待恢复调度。",
                4000,
            )
        else:
            self._status_bar.showMessage(f"已提交任务 #{job_id}：{op}", 3000)
        return job_id

    # ── per-task actions ─────────────────────────────────────────────────────

    def start_pending(self, job_id: int) -> None:
        """手动启动一个 pending job。被行内 ``开始`` 与 ``开始全部`` 调用。"""
        if job_id in self._deleting or self._job_queue.contains(job_id):
            return
        if self.is_paused:
            self._status_bar.showMessage("队列已暂停，请先恢复调度。", 3000)
            return
        row = self._conn.execute(
            "SELECT * FROM processing_jobs WHERE id=? AND status='pending'", (job_id,)
        ).fetchone()
        if row is None:
            return
        media = self._conn.execute(
            "SELECT * FROM media_files WHERE id=?", (row["file_id"],)
        ).fetchone()
        if media is None:
            self._fail_pending(job_id, "源媒体记录不存在。")
            return
        try:
            params = json.loads(row["params"] or "{}")
            if not isinstance(params, dict):
                raise ValueError("任务参数不是对象")
        except (ValueError, TypeError) as exc:
            self._fail_pending(job_id, f"任务参数无法读取：{exc}")
            return
        op = row["operation"]
        processor = self._build_processor(op, params, media["path"], media)
        if processor is None:
            self._fail_pending(job_id, "无法构造处理器，请检查任务参数和工具设置。")
            return
        if getattr(processor, "output_mode", "file") != "file":
            output_dir = ""
            output_stem = ""
        else:
            output = params.get("_job_output")
            if isinstance(output, dict):
                if not all(isinstance(output.get(key), str) for key in ("directory", "stem")):
                    self._fail_pending(job_id, "任务输出路径快照无效。")
                    return
                output_dir = output["directory"]
                output_stem = output["stem"]
            else:
                # Legacy records did not capture resolved output routing.
                output_dir = self._resolve_output_dir(op, params, media)
                output_stem = self._resolve_output_stem(params, media)
                if params.get("preview_start", -1) >= 0 and output_dir:
                    output_dir = str(Path(output_dir) / "preview")
        self._job_queue.submit(job_id, processor, output_dir, output_stem)
        self._status_bar.showMessage(f"已启动任务 #{job_id}", 3000)

    def start_all_pending(self) -> None:
        self.set_paused(False)

    def set_paused(self, paused: bool) -> None:
        self._job_queue.set_paused(paused)
        if paused:
            self._status_bar.showMessage("已暂停后续调度，正在处理的任务会继续完成。", 4000)
        else:
            for row in get_jobs_by_status(self._conn, "pending"):
                self.start_pending(row["id"])
            self._status_bar.showMessage("已恢复队列调度。", 4000)

    def _fail_pending(self, job_id: int, message: str) -> None:
        with transaction(self._conn):
            update_job_status(self._conn, job_id, "error", error_msg=message)
        self._job_panel.on_failed(job_id, message)

    def retry_job(self, job_id: int) -> int | None:
        """Clone the saved request, never erase the original attempt's history."""
        if job_id in self._deleting or self._job_queue.contains(job_id):
            return None
        original = self._conn.execute(
            "SELECT * FROM processing_jobs WHERE id=? AND status IN ('error','cancelled')", (job_id,),
        ).fetchone()
        if original is None:
            return None
        if self._conn.execute("SELECT 1 FROM processing_jobs WHERE retry_of=? LIMIT 1", (job_id,)).fetchone():
            self._status_bar.showMessage("此记录已有后续尝试，请查看最新任务。", 4000)
            return None
        try:
            params = json.loads(original["params"] or "{}")
            if not isinstance(params, dict):
                raise ValueError("任务参数不是对象")
            params["_retry_of"] = job_id
        except (ValueError, TypeError) as exc:
            QMessageBox.warning(self._window, "无法重试", f"原任务参数无法读取：{exc}")
            return None
        data = dict(original)
        data["params"] = json.dumps(params, ensure_ascii=False)
        with transaction(self._conn):
            new_id = create_job(self._conn, data)
        self._job_panel.refresh()
        if not self.is_paused:
            self.start_pending(new_id)
        self._status_bar.showMessage(f"已创建重试任务 #{new_id}，原任务 #{job_id} 保留。", 4000)
        return new_id

    def retry_failed(self, batch_id: str | None = None) -> list[int]:
        from src.core.database.jobs import failed_leaf_jobs
        ids = []
        for job_id in failed_leaf_jobs(self._conn, batch_id):
            new_id = self.retry_job(job_id)
            if new_id is not None:
                ids.append(new_id)
        self._status_bar.showMessage(f"已为 {len(ids)} 个失败任务创建重试，历史记录保留。", 4000)
        return ids

    def cancel_job(self, job_id: int) -> None:
        if self._job_queue.contains(job_id):
            self._job_queue.cancel(job_id)
        else:
            with transaction(self._conn):
                self._conn.execute(
                    "UPDATE processing_jobs SET status='cancelled', finished_at=CURRENT_TIMESTAMP "
                    "WHERE id=? AND status='pending'", (job_id,),
                )
            self._job_panel.refresh()

    def cancel_all(self) -> None:
        rows = self._conn.execute("SELECT id FROM processing_jobs WHERE status IN ('pending','running')").fetchall()
        for row in rows:
            self.cancel_job(row["id"])
        self._status_bar.showMessage("已请求取消所有未完成任务。", 3000)

    def delete_job(self, job_id: int) -> None:
        self._request_delete([job_id])

    def delete_all(self) -> None:
        r = QMessageBox.question(
            self._window, "删除全部任务",
            "确认删除任务队列中所有任务？运行中的任务会先被取消。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if r != QMessageBox.StandardButton.Yes:
            return
        ids = [row[0] for row in self._conn.execute("SELECT id FROM processing_jobs")]
        self._request_delete(ids)

    def clear_finished(self) -> None:
        ids = [row[0] for row in self._conn.execute(
            "SELECT id FROM processing_jobs WHERE status IN ('done','error','cancelled')")]
        self._request_delete(ids)

    def _request_delete(self, ids: list[int]) -> None:
        self._deleting.update(ids)
        self._job_panel.mark_deleting(ids)
        for job_id in ids:
            if self._job_queue.contains(job_id):
                self._job_queue.cancel(job_id)
        self._finish_deletions()

    def _finish_deletions(self, *_args) -> None:
        if not self._deleting:
            return
        ready = [jid for jid in self._deleting if not self._job_queue.contains(jid)]
        if ready:
            error = ""
            try:
                with transaction(self._conn):
                    for job_id in ready:
                        delete_job(self._conn, job_id)
            except sqlite3.Error as exc:
                error = f"移除失败，任务记录已保留，可稍后重试：{exc}"
            self._deleting.difference_update(ready)
            self._job_panel.clear_deleting(ready)
            try:
                self._job_panel.refresh()
            except sqlite3.Error as exc:
                error = error or f"队列暂时无法刷新：{exc}"
            if error:
                self._status_bar.showMessage(error, 8000)
                return
        message = "正在等待任务取消与资源清理…" if self._deleting else "任务记录已移除，已有输出文件保留。"
        self._status_bar.showMessage(message, 4000)

    # ── helpers ───────────────────────────────────────────────────────────────

    def _resolve_output_dir(self, op: str, params: dict, media_row) -> str:
        """计算实际写入磁盘的目录。

        组合规则：``<根目录>/<源父目录名 + 标签>``，其中：
        - 根目录优先级：``params.output_dir`` > 全局 ``app_settings.output_dir`` >
          源文件所在父目录的父目录（保持向后兼容）
        - 源父目录名里出现的英文剧名段，若 ``media_files.title`` 已被剧集名匹配
          填充过，会被替换为对应的中文剧名（其余 release-tag 段保留不动）
        - 标签按当前 op 自动追加，如 ``【降噪】``
        """
        return derive_output_dir(
            op,
            params,
            media_row["path"],
            media_row["title"] if media_row else "",
            global_output_dir=get_setting(self._conn, "output_dir"),
        )

    # ISO 639-2 / 639-1 双向匹配 — FFmpeg 写 streams 表用 639-1，预设用 639-2
    _LANG_ALIASES = LANG_ALIASES

    @classmethod
    def _lang_matches(cls, a: str, b: str) -> bool:
        return lang_matches(a, b)

    def _resolve_default_track_flags(self, params: dict, media_row) -> dict:
        """把预设里的 ``default_audio_lang``/``default_subtitle_lang``（语言码）
        翻译成具体的 ``_resolved_audio_flags`` / ``_resolved_sub_flags`` 数组
        （每元素是 ``(stream_index, flag_1_or_0)``），供 SetDefaultTracks 用。

        未匹配到目标语言时该轨道保持原默认 flag（不强制清 0），避免误清掉
        用户其他文件的合理默认。字幕语言 = ``none`` 时所有字幕轨道都清 0。
        """
        media_id = media_row["id"]
        streams = self._conn.execute(
            "SELECT stream_index, stream_type, language, is_default "
            "FROM media_streams WHERE media_id=? ORDER BY stream_index",
            (media_id,),
        ).fetchall()
        return resolve_default_track_flags(params, streams)

    def _inject_per_file_subtitles(self, params: dict, input_path: str) -> dict:
        """如果 preset 里有 ``subtitle_folder``，按本文件的 SxxExx 在该文件夹找
        对应字幕，写回 params.tracks。返回深拷贝后的新 params，不污染调用方。

        未命中时清空字幕，逐集确认的选择优先于自动匹配。
        """
        return resolve_subtitle_folder_tracks(params, input_path)

    def preview_output(self, media_row, op: str, params: dict) -> tuple[str, str]:
        """计算给定媒体 + 操作 + 预设 params 实际会输出到的（文件夹名, 文件名）。

        用于主窗口顶部"输出预览"展示。不写文件，只做名称推导。
        """
        if media_row is None:
            return ("", "")
        return resolve_output_preview(
            op,
            params,
            media_row["path"],
            media_row["title"],
            global_output_dir=get_setting(self._conn, "output_dir"),
        )

    def _resolve_output_stem(self, params: dict, media_row) -> str:
        """决定输出文件名（不含扩展名）。

        优先级（已反转 — title 优先，让"匹配剧集名"/"应用为剧名"对输出生效）：
        1. ``media_files.title``（匹配/手动改名后的中文标题）
        2. 预设里显式指定的 ``output_stem``（仅当用户主动在 ProcessDialog 文件名
           栏填写时才会被保存；自动默认的源文件名不再写入预设）
        3. 留空 → :class:`JobWorker` 回退到 ``Path(input_path).stem``
        """
        title = media_row["title"] if media_row else ""
        return resolve_output_stem(params, title)

    # ── processor construction ───────────────────────────────────────────────

    def _build_processor(self, op: str, params: dict, input_path: str, row):
        """通过 registry 构造处理器；蓝光弹窗交互在这里完成。"""
        compatibility_error = preset_params_error(op, params)
        if compatibility_error:
            QMessageBox.warning(self._window, "预设组合无效", compatibility_error)
            return None

        if op == "remux_bluray" and not params.get("selected_playlist"):
            source_path = source_path_from_params(params)
            if not source_path:
                QMessageBox.warning(
                    self._window, "蓝光 Remux", "请填入 BDMV 目录或 ISO 镜像路径。"
                )
                return None
            from src.ui.dialogs import PlaylistDialog
            try:
                playlists = self._find_bluray_playlists(params)
            except Exception as exc:
                QMessageBox.warning(self._window, "蓝光 Remux", str(exc))
                return None
            if not playlists:
                QMessageBox.warning(
                    self._window, "蓝光 Remux",
                    "未找到 .mpls 播放列表文件。请确认来源是未加密蓝光结构。"
                )
                return None
            dlg = PlaylistDialog(playlists, self._window)
            if dlg.exec() != PlaylistDialog.DialogCode.Accepted:
                return None
            selected = dlg.selected_playlist()
            if selected is None:
                return None
            params["selected_playlist"] = asdict(selected)

        ctx = BuildContext(
            input_path=input_path,
            params=params,
            duration_sec=row["duration_sec"] or 0.0,
        )
        try:
            p = build_processor(op, ctx)
        except ValueError as ve:
            QMessageBox.warning(self._window, "参数错误", str(ve))
            return None
        except Exception as e:
            QMessageBox.critical(self._window, "处理器错误", str(e))
            return None

        if p is None:
            QMessageBox.warning(self._window, "处理器错误", f"未注册的操作类型：{op}")
            return None

        # preview 参数透传给处理器
        p.preview_start = float(params.get("preview_start", -1.0))
        p.preview_duration = float(params.get("preview_duration", 30.0))
        p.preview_seek_mode = params.get("preview_seek_mode", "fast")
        return p

    def _find_bluray_playlists(self, params: dict):
        """Return playlists for a BDMV folder or temporarily mounted ISO."""
        from src.services.bluray_source import find_source_playlists
        return find_source_playlists(params)

    @staticmethod
    def _command_snapshot(processor) -> str:
        """Best-effort command snapshot for the DB history row."""
        try:
            cmd = processor.build_cmd()
        except Exception as exc:
            cmd = [f"<命令将在运行时生成：{exc}>"]
        return json.dumps(cmd, ensure_ascii=False)
