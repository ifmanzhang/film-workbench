"""Small, isolated UI interaction benchmark; no encoding or stress workload."""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Use a new report path")
    with tempfile.TemporaryDirectory(prefix="film_ui_measure_") as directory:
        os.environ["FILM_UI_TEST_MODE"] = "1"
        from tools.capture_ui import _seed_demo_db
        _seed_demo_db(Path(directory) / "film.db")
        from PyQt6.QtWidgets import QApplication
        from src.ui.main_window import MainWindow
        from src.ui.theme import APP_QSS
        app = QApplication([])
        app.setStyleSheet(APP_QSS)
        start = time.perf_counter()
        window = MainWindow()
        window.show()
        app.processEvents()
        startup_ms = (time.perf_counter() - start) * 1000
        panel = window._preset_param_panel
        window._on_media_selected(1)
        panel.load_preset(None, new=True)
        editor = panel._editor
        editor._apply_params({"codec": "libx265", "cq": 26})
        window._show_workspace(1)
        app.processEvents()
        values = []
        with patch.object(editor, "_collect_params", wraps=editor._collect_params) as collect:
            for i in range(20):
                start = time.perf_counter()
                editor._cq_spin.setValue(20 + i % 10)
                app.processEvents()
                values.append((time.perf_counter() - start) * 1000)
            collections = collect.call_count
        queue = window._job_panel
        window._show_workspace(2)
        app.processEvents()
        queue.on_progress(1, 1)
        with patch.object(queue, "_update_summary", wraps=queue._update_summary) as summary, \
                patch.object(queue, "_update_details", wraps=queue._update_details) as detail:
            start = time.perf_counter()
            for value in range(2, 42):
                queue.on_progress(1, value)
                app.processEvents()
            queue_ms = (time.perf_counter() - start) * 1000
            summaries, details = summary.call_count, detail.call_count
        window._show_workspace(0)
        app.processEvents()
        resets = []
        window._library._model.modelReset.connect(lambda: resets.append(1))
        with patch.object(window._library, "_ensure_chain", wraps=window._library._ensure_chain) as chain:
            start = time.perf_counter()
            for _ in range(20):
                window._library.refresh()
                app.processEvents()
            directory_ms = (time.perf_counter() - start) * 1000
            chain_calls = chain.call_count
        result = {"synthetic_media_rows": 3, "synthetic_job_rows": 5,
                  "visible_workspaces": True,
                  "startup_with_cached_test_tools_ms": round(startup_ms, 3), "parameter_edits": len(values),
                  "parameter_collect_calls": collections, "edit_median_ms": round(statistics.median(values), 3),
                  "edit_p95_ms": round(sorted(values)[18], 3), "queue_updates": 40,
                  "queue_total_ms": round(queue_ms, 3), "queue_summary_calls": summaries,
                  "queue_detail_calls": details, "directory_refreshes": 20,
                  "directory_model_resets": len(resets), "directory_chain_calls": chain_calls,
                  "directory_total_ms": round(directory_ms, 3)}
        with patch.object(panel, "confirm_discard", return_value=True):
            window.close()
        deadline = time.monotonic() + 10
        while not window._shutdown_complete and time.monotonic() < deadline:
            app.processEvents()
        assert window._shutdown_complete
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
