"""Reusable compact form row factories for PyQt panels."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QSlider,
    QSpinBox,
    QWidget,
)

from src.ui.style_roles import set_field_label
from src.ui.widgets import NoWheelComboBox

DEFAULT_ROW_H = 28
DEFAULT_LABEL_W = 120


def make_slider_row(
    label: str,
    lo: float,
    hi: float,
    default: float,
    decimals: int = 0,
    tooltip: str = "",
    *,
    row_h: int = DEFAULT_ROW_H,
    label_w: int = DEFAULT_LABEL_W,
) -> tuple[QWidget, QDoubleSpinBox | QSpinBox]:
    """Return a compact single-line slider + spinbox row."""
    scale = 10 ** decimals
    w = QWidget()
    w.setFixedHeight(row_h)
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(6)

    lbl = QLabel(label + ":")
    lbl.setFixedWidth(label_w)
    set_field_label(lbl)
    if tooltip:
        lbl.setToolTip(tooltip)
    lay.addWidget(lbl)

    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(int(lo * scale), int(hi * scale))
    slider.setValue(int(round(default * scale)))
    slider.setFixedHeight(20)
    if tooltip:
        slider.setToolTip(tooltip)
    lay.addWidget(slider, stretch=1)

    if decimals > 0:
        spin: QDoubleSpinBox | QSpinBox = QDoubleSpinBox()
        spin.setDecimals(decimals)
        spin.setRange(lo, hi)
        spin.setSingleStep(1.0 / scale)
        spin.setValue(default)
        slider.valueChanged.connect(lambda v, sp=spin, sc=scale: sp.setValue(v / sc))
        spin.valueChanged.connect(lambda v, sl=slider, sc=scale: sl.setValue(int(round(v * sc))))
    else:
        spin = QSpinBox()
        spin.setRange(int(lo), int(hi))
        spin.setValue(int(default))
        slider.valueChanged.connect(spin.setValue)
        spin.valueChanged.connect(slider.setValue)

    spin.setFixedWidth(60)
    spin.setFixedHeight(22)
    if tooltip:
        spin.setToolTip(tooltip)
    lay.addWidget(spin)
    return w, spin


def make_check_row(
    label: str,
    default: bool = True,
    tooltip: str = "",
    *,
    row_h: int = DEFAULT_ROW_H,
    label_w: int = DEFAULT_LABEL_W,
) -> tuple[QWidget, QCheckBox]:
    """Return a compact checkbox row."""
    w = QWidget()
    w.setFixedHeight(row_h)
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(6)

    lbl = QLabel(label + ":")
    lbl.setFixedWidth(label_w)
    set_field_label(lbl)
    if tooltip:
        lbl.setToolTip(tooltip)
    lay.addWidget(lbl)

    cb = QCheckBox()
    cb.setChecked(default)
    if tooltip:
        cb.setToolTip(tooltip)
    lay.addWidget(cb)
    lay.addStretch()
    return w, cb


def make_combo_row(
    label: str,
    items: list[tuple[str, object]],
    tooltip: str = "",
    *,
    row_h: int = DEFAULT_ROW_H,
    label_w: int = DEFAULT_LABEL_W,
) -> tuple[QWidget, NoWheelComboBox]:
    """Return a compact combobox row."""
    w = QWidget()
    w.setFixedHeight(row_h)
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(6)

    lbl = QLabel(label + ":")
    lbl.setFixedWidth(label_w)
    set_field_label(lbl)
    if tooltip:
        lbl.setToolTip(tooltip)
    lay.addWidget(lbl)

    combo = NoWheelComboBox()
    for text, data in items:
        combo.addItem(text, data)
    if tooltip:
        combo.setToolTip(tooltip)
    lay.addWidget(combo, stretch=1)
    return w, combo
