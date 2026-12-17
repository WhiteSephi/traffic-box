"""Modular visual components for the live Internet-Diagnose tab (pipeline, threshold bars, cards)."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QHideEvent, QPainter, QPainterPath, QPen, QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

# (fg_hex, bg_rgba, border_rgba)
STAGE_PALETTES: dict[str, tuple[str, str, str]] = {
    "ok": ("#00E676", "rgba(0, 230, 118, 0.13)", "rgba(0, 230, 118, 0.42)"),
    "warn": ("#FFAB00", "rgba(255, 171, 0, 0.16)", "rgba(255, 171, 0, 0.48)"),
    "dns_err": ("#FF7043", "rgba(255, 112, 67, 0.16)", "rgba(255, 112, 67, 0.48)"),
    "error": ("#FF5252", "rgba(255, 82, 82, 0.16)", "rgba(255, 82, 82, 0.48)"),
    "lan_err": ("#BB86FC", "rgba(187, 134, 252, 0.16)", "rgba(187, 134, 252, 0.48)"),
    "neutral": ("#94A3B8", "rgba(148, 163, 184, 0.10)", "rgba(148, 163, 184, 0.30)"),
    "info": ("#38BDF8", "rgba(56, 189, 248, 0.14)", "rgba(56, 189, 248, 0.42)"),
    "mobile": ("#C084FC", "rgba(192, 132, 252, 0.14)", "rgba(192, 132, 252, 0.42)"),
}

STAGE_ICONS: dict[str, str] = {
    "ok": "✓",
    "warn": "⚠",
    "dns_err": "✕",
    "error": "✕",
    "lan_err": "✕",
    "neutral": "…",
}


def style_badge_label(label: QLabel, state: str, *, font_pt: float = 7.7) -> None:
    """Apply consistent pill styling to a status or context badge QLabel."""
    fg, bg, bdr = STAGE_PALETTES.get(state, STAGE_PALETTES["neutral"])
    label.setStyleSheet(
        f"QLabel {{ color: {fg}; background-color: {bg}; border: 1px solid {bdr}; "
        f"border-radius: 9px; padding: 1px 8px; font-weight: bold; font-size: {font_pt}pt; }}"
    )


class MetricThresholdBar(QWidget):
    """Compact horizontal bar comparing a live metric against learned baseline and warn threshold."""

    def __init__(self, height: int = 10, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._value: float | None = None
        self._threshold: float | None = None
        self._baseline: float | None = None
        self._bar_color: str = "#00E676"
        self.setFixedHeight(max(8, int(height)))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_metrics(
        self,
        value: float | None,
        *,
        threshold: float | None = None,
        baseline: float | None = None,
        state: str = "ok",
    ) -> None:
        """Update current value, optional baseline/threshold ticks, and bar color."""
        self._value = max(0.0, float(value)) if value is not None else None
        self._threshold = max(1.0, float(threshold)) if (threshold is not None and threshold > 0) else None
        self._baseline = max(0.0, float(baseline)) if (baseline is not None and baseline >= 0) else None
        fg, _, _ = STAGE_PALETTES.get(state, STAGE_PALETTES["neutral"])
        self._bar_color = fg
        self.update()

    def _effective_scale_max(self) -> float:
        candidates = [10.0]
        if self._threshold is not None:
            candidates.append(self._threshold * 1.35)
        if self._value is not None:
            candidates.append(self._value * 1.18)
        if self._baseline is not None:
            candidates.append(self._baseline * 1.5)
        return max(candidates)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        if w <= 4.0 or h <= 4.0:
            painter.end()
            return

        track_rect = QRectF(0.0, 1.5, w, h - 3.0)
        radius = (h - 3.0) / 2.0

        # Background track
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#263040"))
        painter.drawRoundedRect(track_rect, radius, radius)

        scale_max = self._effective_scale_max()

        # Value fill
        if self._value is not None:
            frac = max(0.0, min(1.0, self._value / scale_max))
            fill_w = max(4.0, w * frac) if self._value > 0.0 else 0.0
            if fill_w > 0.0:
                painter.setBrush(QColor(self._bar_color))
                painter.drawRoundedRect(QRectF(0.0, 1.5, fill_w, h - 3.0), radius, radius)

        # Learned baseline marker (subtle light tick)
        if self._baseline is not None and self._baseline > 0.0:
            bx = max(2.0, min(w - 2.0, w * (self._baseline / scale_max)))
            painter.setPen(QPen(QColor("#CBD5E1"), 1.6))
            painter.drawLine(QPointF(bx, 0.5), QPointF(bx, h - 0.5))

        # Warning threshold marker (amber tick)
        if self._threshold is not None:
            tx = max(2.0, min(w - 2.0, w * (self._threshold / scale_max)))
            painter.setPen(QPen(QColor("#FFAB00"), 2.0))
            painter.drawLine(QPointF(tx, 0.5), QPointF(tx, h - 0.5))

        painter.end()


class _PipelineConnector(QWidget):
    """Animated directional connector arrow between two pipeline nodes."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color: str = "#94A3B8"
        self._broken: bool = False
        self._pulse_pos: float | None = None
        self.setFixedSize(26, 22)

    def set_visual(self, color: str, *, broken: bool = False, pulse_pos: float | None = None) -> None:
        changed = (
            self._color != color
            or self._broken != broken
            or self._pulse_pos != pulse_pos
        )
        self._color = color
        self._broken = broken
        self._pulse_pos = pulse_pos
        if changed:
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = float(self.width())
        h = float(self.height())
        cy = h / 2.0
        col = QColor(self._color)

        if self._broken:
            # Dashed broken line with central X
            pen = QPen(col, 1.8, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(QPointF(2.0, cy), QPointF(w - 2.0, cy))
            cx = w / 2.0
            painter.setPen(QPen(col, 2.0, Qt.PenStyle.SolidLine))
            painter.drawLine(QPointF(cx - 3.5, cy - 3.5), QPointF(cx + 3.5, cy + 3.5))
            painter.drawLine(QPointF(cx + 3.5, cy - 3.5), QPointF(cx - 3.5, cy + 3.5))
            painter.end()
            return

        # Solid subtle line + arrowhead
        line_col = QColor(col)
        line_col.setAlpha(170)
        painter.setPen(QPen(line_col, 1.8))
        painter.drawLine(QPointF(2.0, cy), QPointF(w - 7.0, cy))

        head = QPainterPath()
        head.moveTo(w - 2.0, cy)
        head.lineTo(w - 7.5, cy - 3.6)
        head.lineTo(w - 7.5, cy + 3.6)
        head.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        painter.drawPath(head)

        # Subtle traveling probe pulse dot
        if self._pulse_pos is not None and 0.0 <= self._pulse_pos <= 1.0:
            px = 2.0 + (w - 8.0) * self._pulse_pos
            glow = QColor(col)
            glow.setAlpha(85)
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(px, cy), 4.4, 4.4)
            painter.setBrush(QColor("#F8FAFC"))
            painter.drawEllipse(QPointF(px, cy), 2.0, 2.0)

        painter.end()


class ConnectionPipelineBar(QFrame):
    """Horizontal 4-stage visual connection chain with a subtle, zero-idle-CPU probe pulse."""

    _TICK_MS: int = 50
    _NORMAL_STEP: float = 0.022  # ~2.3 s per full cycle
    _FAST_STEP: float = 0.060  # ~0.85 s on manual recheck

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PipelineBar")
        self.setStyleSheet(
            "QFrame#PipelineBar { background-color: #171D26; border: 1px solid #263040; border-radius: 6px; }"
        )
        self._active: bool = False
        self._phase: float = 0.0
        self._fast_cycles_left: int = 0
        self._stage_states: list[str] = ["neutral", "neutral", "neutral", "neutral"]

        self._timer = QTimer(self)
        self._timer.setInterval(self._TICK_MS)
        self._timer.timeout.connect(self._advance_pulse)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(2)

        self._lbl_pc = QLabel("PC")
        self._lbl_pc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_pc.setStyleSheet(
            "QLabel { color: #CBD5E1; background-color: rgba(148, 163, 184, 0.10); "
            "border: 1px solid #334155; border-radius: 5px; padding: 4px 9px; "
            "font-weight: bold; font-size: 8.3pt; }"
        )
        layout.addWidget(self._lbl_pc, 0)

        self._stage_titles = ("1. Gateway", "2. Internet", "3. DNS", "4. Qualität")
        self._node_labels: list[QLabel] = []
        self._connectors: list[_PipelineConnector] = []

        for title in self._stage_titles:
            conn = _PipelineConnector(self)
            self._connectors.append(conn)
            layout.addWidget(conn, 0)

            lbl = QLabel(f"{title}  …")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self._node_labels.append(lbl)
            layout.addWidget(lbl, 1)

        self.set_states("neutral", "neutral", "neutral", "neutral")

    @property
    def stage_states(self) -> tuple[str, str, str, str]:
        """Return current (lan, internet, dns, quality) visual states."""
        return (
            self._stage_states[0],
            self._stage_states[1],
            self._stage_states[2],
            self._stage_states[3],
        )

    def set_states(
        self,
        lan_state: str,
        internet_state: str,
        dns_state: str,
        quality_state: str,
        *,
        tooltips: tuple[str, str, str, str] | None = None,
    ) -> None:
        """Update node badges, colors, and connector status."""
        self._stage_states = [lan_state, internet_state, dns_state, quality_state]
        for idx, (title, st) in enumerate(zip(self._stage_titles, self._stage_states)):
            fg, bg, bdr = STAGE_PALETTES.get(st, STAGE_PALETTES["neutral"])
            icon = STAGE_ICONS.get(st, "…")
            lbl = self._node_labels[idx]
            lbl.setText(f"{title}  {icon}")
            lbl.setStyleSheet(
                f"QLabel {{ color: {fg}; background-color: {bg}; border: 1px solid {bdr}; "
                "border-radius: 5px; padding: 4px 8px; font-weight: bold; font-size: 8.3pt; }"
            )
            if tooltips is not None and idx < len(tooltips):
                lbl.setToolTip(tooltips[idx])
        self._refresh_connectors()

    def set_active(self, active: bool) -> None:
        """Enable or pause pulse animation depending on dialog/tab visibility."""
        self._active = bool(active)
        self._sync_timer()

    def trigger_recheck_pulse(self) -> None:
        """Run one brisk visual pulse across the chain when the user clicks 'Jetzt prüfen'."""
        self._phase = 0.0
        self._fast_cycles_left = 1
        self._sync_timer()
        self._refresh_connectors()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        if self._timer.isActive():
            self._timer.stop()

    def _sync_timer(self) -> None:
        should_run = self._active and self.isVisible()
        if should_run and not self._timer.isActive():
            self._timer.start()
        elif not should_run and self._timer.isActive():
            self._timer.stop()

    def _reachable_connector_count(self) -> int:
        """Count how many links from left to right can carry the live pulse."""
        hard_fail = {"error", "lan_err", "dns_err"}
        count = 0
        for st in self._stage_states:
            if st in hard_fail or st == "neutral":
                break
            count += 1
        return count

    def _advance_pulse(self) -> None:
        step = self._FAST_STEP if self._fast_cycles_left > 0 else self._NORMAL_STEP
        self._phase += step
        if self._phase >= 1.25:  # brief calm pause between pulses
            self._phase = 0.0
            if self._fast_cycles_left > 0:
                self._fast_cycles_left -= 1
        self._refresh_connectors()

    def _refresh_connectors(self) -> None:
        hard_fail = {"error", "lan_err", "dns_err"}
        reachable = self._reachable_connector_count()
        blocked_downstream = False

        for idx, conn in enumerate(self._connectors):
            st = self._stage_states[idx]
            if blocked_downstream:
                fg = STAGE_PALETTES["neutral"][0]
                conn.set_visual(fg, broken=False, pulse_pos=None)
                continue

            if st in hard_fail:
                fg = STAGE_PALETTES.get(st, STAGE_PALETTES["error"])[0]
                conn.set_visual(fg, broken=True, pulse_pos=None)
                blocked_downstream = True
                continue

            fg = STAGE_PALETTES.get(st, STAGE_PALETTES["neutral"])[0]
            pulse_pos: float | None = None
            if reachable > 0 and idx < reachable and self._phase <= 1.0:
                seg_start = idx / float(reachable)
                seg_end = (idx + 1) / float(reachable)
                if seg_start <= self._phase <= seg_end:
                    pulse_pos = (self._phase - seg_start) / max(1e-6, seg_end - seg_start)
            conn.set_visual(fg, broken=False, pulse_pos=pulse_pos)


class StageStatusCard(QFrame):
    """Structured dark diagnosis card with colored left accent, badge, readout, and optional bars."""

    def __init__(self, title: str, tooltip: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("StageCard")
        if tooltip:
            self.setToolTip(tooltip)

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(11, 9, 11, 9)
        self._layout.setSpacing(4)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self.lbl_title = QLabel(title)
        self.lbl_title.setStyleSheet(
            "QLabel { color: #CBD5E1; font-size: 8.6pt; font-weight: bold; border: none; }"
        )
        self.lbl_badge = QLabel("Prüfe…")
        hdr.addWidget(self.lbl_title)
        hdr.addStretch(1)
        hdr.addWidget(self.lbl_badge)
        self._layout.addLayout(hdr)

        self.lbl_main = QLabel("-")
        self.lbl_main.setStyleSheet(
            "QLabel { color: #F8FAFC; font-size: 12.5pt; font-weight: bold; border: none; }"
        )
        self._layout.addWidget(self.lbl_main)

        self.body_layout = QVBoxLayout()
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(3)
        self._layout.addLayout(self.body_layout)

        self.lbl_detail = QLabel("-")
        self.lbl_detail.setWordWrap(True)
        self.lbl_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_detail.setStyleSheet("QLabel { color: #CBD5E1; font-size: 8.2pt; border: none; }")
        self._layout.addWidget(self.lbl_detail)

        self.lbl_hint = QLabel("")
        self.lbl_hint.setWordWrap(True)
        self.lbl_hint.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_hint.setStyleSheet("QLabel { color: #94A3B8; font-size: 7.7pt; border: none; }")
        self._layout.addWidget(self.lbl_hint)

        self.set_state("neutral", "Prüfe…")

    def set_state(self, state: str, badge_text: str) -> None:
        """Update card left accent color and status pill badge."""
        fg, _, _ = STAGE_PALETTES.get(state, STAGE_PALETTES["neutral"])
        self.setStyleSheet(
            f"QFrame#StageCard {{ background-color: #1E2530; border: 1px solid #2D3748; "
            f"border-left: 4px solid {fg}; border-radius: 6px; }}"
        )
        self.lbl_badge.setText(badge_text)
        style_badge_label(self.lbl_badge, state, font_pt=7.5)
