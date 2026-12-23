"""Helpers for applying dynamic QSS roles."""
from __future__ import annotations

from typing import Literal

from PyQt6.QtWidgets import QWidget


StatusState = Literal["muted", "info", "success", "warning", "error"]
HintSize = Literal["small", "normal"]
FieldLabelSize = Literal["normal", "large"]


def refresh_widget_style(widget: QWidget) -> None:
    """Refresh a widget after dynamic QSS properties change."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def set_status_label(
    widget: QWidget,
    state: StatusState = "muted",
    *,
    strong: bool = False,
) -> None:
    """Apply the shared status-label theme role and refresh dynamic QSS."""
    widget.setProperty("role", "status")
    widget.setProperty("state", state)
    widget.setProperty("emphasis", "strong" if strong else "normal")
    refresh_widget_style(widget)


def set_hint_label(widget: QWidget, size: HintSize = "small") -> None:
    """Apply the shared low-emphasis hint-label theme role."""
    widget.setProperty("role", "hint")
    widget.setProperty("variant", size)
    refresh_widget_style(widget)


def set_field_label(widget: QWidget, size: FieldLabelSize = "normal") -> None:
    """Apply the shared compact form-field label theme role."""
    widget.setProperty("role", "fieldLabel")
    widget.setProperty("variant", size)
    refresh_widget_style(widget)
