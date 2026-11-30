"""Long-term Ping & Jitter statistics tab, QPainter trend graph, and hourly profile widget."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from src.api.ping_history import (
    HealthChronicleSummary,
    HealthEvent,
    HourlyProfileEntry,
    PingHistoryBucket,
    PingHistoryStore,
    PingHistorySummary,
)
from src.config import AppConfig


_EVENT_STYLE: dict[str, tuple[str, str]] = {
    "offline": ("Offline", "#FF5252"),
    "zombie_wan": ("Verbindung hängt", "#FF5252"),
    "dns_error": ("DNS-Störung", "#FF7043"),
    "lan_error": ("LAN-Problem", "#BB86FC"),
    "degraded": ("Eingeschränkt", "#FFAB00"),
}


def _fmt_duration(seconds: int) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        m, rem = divmod(s, 60)
        return f"{m} Min" if rem == 0 else f"{m}m {rem}s"
    h, rem = divmod(s, 3600)
    m = rem // 60
    return f"{h}h {m:02d}m"


def _fmt_ms(val: float | None, decimals: int = 1) -> str:
    if val is None:
        return "–"
    return f"{val:.{decimals}f} ms".replace(".", ",")


def _fmt_size(size_bytes: int) -> str:
    if size_bytes <= 0:
        return "0 KB"
    if size_bytes < 1024 * 1024:
        return f"{max(1, size_bytes // 1024)} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB".replace(".", ",")


class PingHistoryGraphWidget(QWidget):
    """Dual-panel QPainter chart: Ping corridor (Min-p95) + Median + Loss markers, and Jitter."""

    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self._buckets: list[PingHistoryBucket] = []
        self._overall_median_ms: float | None = None
        self._hover_idx: int | None = None
        self._hours: int | None = 24
        self._show_lan: bool = True
        self._show_dns: bool = False
        self.setMinimumHeight(210)
        self.setMouseTracking(True)

    def set_data(
        self,
        buckets: list[PingHistoryBucket],
        overall_median_ms: float | None,
        hours: int | None,
        *,
        show_lan: bool = True,
        show_dns: bool = False,
    ) -> None:
        self._buckets = list(buckets)
        self._overall_median_ms = overall_median_ms
        self._hours = hours
        self._show_lan = show_lan
        self._show_dns = show_dns
        self._hover_idx = None
        self.update()

    def leaveEvent(self, event: QEvent) -> None:
        if self._hover_idx is not None:
            self._hover_idx = None
            self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._buckets:
            return
        plot_left = 44.0
        plot_right = float(self.width()) - 10.0
        x = event.position().x()
        if x < plot_left or x > plot_right or plot_right <= plot_left:
            if self._hover_idx is not None:
                self._hover_idx = None
                self.update()
            return

        t0 = self._buckets[0].bucket_ts
        t1 = self._buckets[-1].bucket_ts
        if t1 <= t0:
            idx = 0
        else:
            target_ts = t0 + ((x - plot_left) / (plot_right - plot_left)) * (t1 - t0)
            idx = min(
                range(len(self._buckets)),
                key=lambda i: abs(self._buckets[i].bucket_ts - target_ts),
            )
        if idx != self._hover_idx:
            self._hover_idx = idx
            self.update()

    def paintEvent(self, _event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        painter.fillRect(QRectF(0, 0, w, h), QColor("#141922"))

        left_pad = 44.0
        right_pad = 10.0
        top_pad = 12.0
        bottom_pad = 22.0
        gap = 14.0

        avail_w = max(40.0, w - left_pad - right_pad)
        avail_h = max(80.0, h - top_pad - bottom_pad - gap)
        ping_h = avail_h * 0.64
        jit_h = avail_h * 0.36

        ping_rect = QRectF(left_pad, top_pad, avail_w, ping_h)
        jit_rect = QRectF(left_pad, top_pad + ping_h + gap, avail_w, jit_h)

        # Panel frames
        border_pen = QPen(QColor("#2D3748"), 1.0)
        painter.setPen(border_pen)
        painter.drawRect(ping_rect)
        painter.drawRect(jit_rect)

        font_sm = QFont()
        font_sm.setPointSize(8)
        painter.setFont(font_sm)

        if not self._buckets:
            painter.setPen(QColor("#94A3B8"))
            painter.drawText(
                QRectF(left_pad + 6, top_pad, max(20.0, avail_w - 12), avail_h),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                "Noch keine Messwerte im gewählten Zeitraum vorhanden.",
            )
            return

        # Compute Y ceilings
        p_vals = [
            v
            for b in self._buckets
            for v in (
                b.ping_p95,
                b.ping_median,
                b.ping_min,
                b.lan_ping_median if self._show_lan else None,
                b.dns_median if self._show_dns else None,
            )
            if v is not None
        ]
        ping_max_y = max(25.0, (max(p_vals) * 1.15) if p_vals else 50.0)
        j_vals = [
            v
            for b in self._buckets
            for v in (b.jitter_p95, b.jitter_avg)
            if v is not None
        ]
        jit_max_y = max(5.0, (max(j_vals) * 1.2) if j_vals else 10.0)

        t0 = self._buckets[0].bucket_ts
        t1 = self._buckets[-1].bucket_ts
        span = max(60, t1 - t0) if t1 > t0 else max(60, self._buckets[0].bucket_seconds)

        def _x_for(ts: int) -> float:
            if t1 <= t0:
                return ping_rect.left() + ping_rect.width() * 0.5
            return ping_rect.left() + ((ts - t0) / float(span)) * ping_rect.width()

        def _y_ping(val: float) -> float:
            ratio = max(0.0, min(1.0, val / ping_max_y))
            return ping_rect.bottom() - ratio * (ping_rect.height() - 4.0) - 2.0

        def _y_jit(val: float) -> float:
            ratio = max(0.0, min(1.0, val / jit_max_y))
            return jit_rect.bottom() - ratio * (jit_rect.height() - 3.0) - 1.0

        # Grid & Y-axis labels
        grid_pen = QPen(QColor("#232B38"), 1.0)
        for rect, max_y, label_prefix in (
            (ping_rect, ping_max_y, "Ping"),
            (jit_rect, jit_max_y, "Jitter"),
        ):
            painter.setPen(grid_pen)
            for frac in (0.25, 0.5, 0.75):
                gy = rect.bottom() - frac * rect.height()
                painter.drawLine(QPointF(rect.left(), gy), QPointF(rect.right(), gy))
            painter.setPen(QColor("#94A3B8"))
            painter.drawText(
                QRectF(2, rect.top() - 2, left_pad - 6, 14),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop,
                f"{max_y:.0f}",
            )
            painter.drawText(
                QRectF(2, rect.bottom() - 12, left_pad - 6, 14),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
                "0 ms",
            )
            painter.drawText(
                QPointF(rect.left() + 6, rect.top() + 12),
                label_prefix,
            )

        ping_col = QColor(self.config.ping_color)
        jit_col = QColor(self.config.jitter_color)

        # Draw segments broken on time gaps (> 2.2 * bucket_seconds) or 100% loss
        segments: list[list[PingHistoryBucket]] = []
        current_seg: list[PingHistoryBucket] = []
        for idx, b in enumerate(self._buckets):
            if b.ping_median is None:
                if current_seg:
                    segments.append(current_seg)
                    current_seg = []
                continue
            if current_seg:
                prev = current_seg[-1]
                gap_limit = max(prev.bucket_seconds, b.bucket_seconds) * 2.2
                if (b.bucket_ts - prev.bucket_ts) > gap_limit:
                    segments.append(current_seg)
                    current_seg = []
            current_seg.append(b)
        if current_seg:
            segments.append(current_seg)

        # 1. Ping Min–p95 corridor band + Median line
        band_col = QColor(ping_col)
        band_col.setAlpha(45)
        med_pen = QPen(ping_col, 1.8)

        for seg in segments:
            if len(seg) >= 2:
                band_path = QPainterPath()
                line_path = QPainterPath()
                for i, b in enumerate(seg):
                    x = _x_for(b.bucket_ts)
                    top_v = b.ping_p95 if b.ping_p95 is not None else (b.ping_median or 0.0)
                    y_top = _y_ping(top_v)
                    y_med = _y_ping(b.ping_median or 0.0)
                    if i == 0:
                        band_path.moveTo(x, y_top)
                        line_path.moveTo(x, y_med)
                    else:
                        band_path.lineTo(x, y_top)
                        line_path.lineTo(x, y_med)
                for b in reversed(seg):
                    x = _x_for(b.bucket_ts)
                    bot_v = b.ping_min if b.ping_min is not None else (b.ping_median or 0.0)
                    band_path.lineTo(x, _y_ping(bot_v))
                band_path.closeSubpath()
                painter.fillPath(band_path, band_col)
                painter.setPen(med_pen)
                painter.drawPath(line_path)
            else:
                b = seg[0]
                x = _x_for(b.bucket_ts)
                y_med = _y_ping(b.ping_median or 0.0)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(ping_col)
                painter.drawEllipse(QPointF(x, y_med), 2.5, 2.5)
                painter.setBrush(Qt.BrushStyle.NoBrush)

        # Overall Median dashed reference line
        if self._overall_median_ms is not None and self._overall_median_ms <= ping_max_y:
            ref_y = _y_ping(self._overall_median_ms)
            ref_pen = QPen(QColor(255, 255, 255, 110), 1.0, Qt.PenStyle.DashLine)
            painter.setPen(ref_pen)
            painter.drawLine(QPointF(ping_rect.left(), ref_y), QPointF(ping_rect.right(), ref_y))

        # Optional LAN-Ping & DNS-Latency overlays
        for enabled, attr, col_hex, pen_style in (
            (self._show_lan, "lan_ping_median", "#BB86FC", Qt.PenStyle.SolidLine),
            (self._show_dns, "dns_median", "#00E676", Qt.PenStyle.DotLine),
        ):
            if not enabled:
                continue
            ov_pen = QPen(QColor(col_hex), 1.3, pen_style)
            painter.setPen(ov_pen)
            ov_path = QPainterPath()
            started = False
            prev_ts: int | None = None
            prev_step: int = 60
            for b in self._buckets:
                val = getattr(b, attr, None)
                if val is None:
                    started = False
                    prev_ts = None
                    continue
                if prev_ts is not None and (b.bucket_ts - prev_ts) > max(prev_step, b.bucket_seconds) * 2.2:
                    started = False
                pt = QPointF(_x_for(b.bucket_ts), _y_ping(float(val)))
                if not started:
                    ov_path.moveTo(pt)
                    started = True
                else:
                    ov_path.lineTo(pt)
                prev_ts = b.bucket_ts
                prev_step = b.bucket_seconds
            painter.drawPath(ov_path)

        # Loss markers (red ticks at bottom of Ping panel)
        loss_col = QColor("#FF5252")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(loss_col)
        for b in self._buckets:
            if b.loss_count > 0:
                lx = _x_for(b.bucket_ts)
                if b.ping_median is None:
                    # Total outage bar
                    painter.setOpacity(0.35)
                    painter.drawRect(QRectF(lx - 1.5, ping_rect.top() + 1, 3.0, ping_rect.height() - 2))
                    painter.setOpacity(1.0)
                else:
                    painter.drawEllipse(QPointF(lx, ping_rect.bottom() - 4.0), 2.5, 2.5)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # 2. Jitter bars / area + p95 line
        jit_fill = QColor(jit_col)
        jit_fill.setAlpha(140)
        bar_w = max(2.0, min(6.0, avail_w / max(1, len(self._buckets)) * 0.75))
        for b in self._buckets:
            if b.jitter_avg is None:
                continue
            jx = _x_for(b.bucket_ts)
            jy = _y_jit(b.jitter_avg)
            painter.fillRect(
                QRectF(jx - bar_w * 0.5, jy, bar_w, jit_rect.bottom() - jy),
                jit_fill,
            )

        # X-axis timestamps
        painter.setPen(QColor("#94A3B8"))
        fmt = "%H:%M" if (self._hours is not None and self._hours <= 48) else "%d.%m. %H:%M"
        ticks = 5
        for i in range(ticks):
            frac = i / float(ticks - 1)
            tx = ping_rect.left() + frac * ping_rect.width()
            ts = int(t0 + frac * span)
            lbl = datetime.fromtimestamp(ts).strftime(fmt)
            align = Qt.AlignmentFlag.AlignCenter
            rx = tx - 40.0
            if i == 0:
                align = Qt.AlignmentFlag.AlignLeft
                rx = tx
            elif i == ticks - 1:
                align = Qt.AlignmentFlag.AlignRight
                rx = tx - 80.0
            painter.drawText(QRectF(rx, jit_rect.bottom() + 3, 80.0, 16.0), align, lbl)

        # Hover crosshair & tooltip box
        if self._hover_idx is not None and 0 <= self._hover_idx < len(self._buckets):
            hb = self._buckets[self._hover_idx]
            hx = _x_for(hb.bucket_ts)
            cross_pen = QPen(QColor(255, 255, 255, 140), 1.0, Qt.PenStyle.DotLine)
            painter.setPen(cross_pen)
            painter.drawLine(QPointF(hx, ping_rect.top()), QPointF(hx, jit_rect.bottom()))

            ts_str = datetime.fromtimestamp(hb.bucket_ts).strftime("%d.%m.%Y %H:%M")
            extra_parts: list[str] = []
            if hb.lan_ping_median is not None:
                extra_parts.append(f"LAN: {_fmt_ms(hb.lan_ping_median)}")
            if hb.dns_median is not None:
                extra_parts.append(f"DNS: {_fmt_ms(hb.dns_median)}")
            lines = [
                f"{ts_str} ({hb.endpoint})",
                f"Ping: {_fmt_ms(hb.ping_median)} (Min {_fmt_ms(hb.ping_min)} / p95 {_fmt_ms(hb.ping_p95)})",
                f"Jitter: {_fmt_ms(hb.jitter_avg)} (p95 {_fmt_ms(hb.jitter_p95)})",
                f"Verlust: {hb.loss_pct:.1f} % ({hb.loss_count}/{hb.sample_count}) • Last: {hb.avg_util_pct:.0f} %",
            ]
            if extra_parts:
                lines.append(" • ".join(extra_parts))
            fm = QFontMetrics(font_sm)
            box_w = max(fm.horizontalAdvance(line) for line in lines) + 16
            box_h = len(lines) * (fm.height() + 2) + 10
            bx = hx + 10.0
            if bx + box_w > ping_rect.right():
                bx = hx - box_w - 10.0
            by = ping_rect.top() + 6.0

            box_rect = QRectF(bx, by, box_w, box_h)
            painter.fillRect(box_rect, QColor(15, 23, 34, 230))
            painter.setPen(QPen(QColor("#475569"), 1.0))
            painter.drawRect(box_rect)
            painter.setPen(QColor("#F8FAFC"))
            ty = by + 6.0
            for line in lines:
                painter.drawText(QPointF(bx + 8.0, ty + fm.ascent()), line)
                ty += fm.height() + 2


class HourlyProfileWidget(QWidget):
    """24-hour time-of-day bar profile (00..23) highlighting rush-hour latency/jitter."""

    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self._entries: list[HourlyProfileEntry] = []
        self._hover_hour: int | None = None
        self.setMinimumHeight(115)
        self.setMaximumHeight(135)
        self.setMouseTracking(True)

    def set_entries(self, entries: list[HourlyProfileEntry]) -> None:
        self._entries = list(entries)
        self._hover_hour = None
        self.update()

    def leaveEvent(self, event: QEvent) -> None:
        if self._hover_hour is not None:
            self._hover_hour = None
            self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._entries:
            return
        left_pad = 38.0
        right_pad = 10.0
        avail_w = max(24.0, float(self.width()) - left_pad - right_pad)
        x = event.position().x()
        if left_pad <= x <= left_pad + avail_w:
            hr = min(23, max(0, int(((x - left_pad) / avail_w) * 24.0)))
            if hr != self._hover_hour:
                self._hover_hour = hr
                self.update()
        elif self._hover_hour is not None:
            self._hover_hour = None
            self.update()

    def paintEvent(self, _event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        painter.fillRect(QRectF(0, 0, w, h), QColor("#141922"))

        left_pad = 38.0
        right_pad = 10.0
        top_pad = 10.0
        bottom_pad = 20.0
        rect = QRectF(left_pad, top_pad, max(40.0, w - left_pad - right_pad), max(40.0, h - top_pad - bottom_pad))

        painter.setPen(QPen(QColor("#2D3748"), 1.0))
        painter.drawRect(rect)

        font_sm = QFont()
        font_sm.setPointSize(8)
        painter.setFont(font_sm)

        vals = [e.median_ping_ms for e in self._entries if e.median_ping_ms is not None]
        if not vals:
            painter.setPen(QColor("#94A3B8"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Noch kein Tageszeit-Profil verfügbar.")
            return

        sorted_vals = sorted(vals)
        base_med = sorted_vals[len(sorted_vals) // 2]
        max_y = max(20.0, max(vals) * 1.18)

        painter.setPen(QColor("#94A3B8"))
        painter.drawText(QRectF(2, rect.top() - 2, left_pad - 6, 14), Qt.AlignmentFlag.AlignRight, f"{max_y:.0f}")
        painter.drawText(QRectF(2, rect.bottom() - 12, left_pad - 6, 14), Qt.AlignmentFlag.AlignRight, "0 ms")

        col_w = rect.width() / 24.0
        bar_w = max(4.0, col_w * 0.65)
        ping_col = QColor(self.config.ping_color)
        warn_col = QColor("#FFAB00")

        for e in self._entries:
            cx = rect.left() + (e.hour + 0.5) * col_w
            if e.median_ping_ms is not None:
                bh = max(2.0, (e.median_ping_ms / max_y) * (rect.height() - 4.0))
                is_elevated = e.median_ping_ms > max(base_med * 1.35, base_med + 8.0)
                fill = QColor(warn_col if is_elevated else ping_col)
                fill.setAlpha(210 if self._hover_hour == e.hour else 155)
                painter.fillRect(
                    QRectF(cx - bar_w * 0.5, rect.bottom() - bh, bar_w, bh),
                    fill,
                )
            if e.hour % 3 == 0:
                painter.setPen(QColor("#94A3B8"))
                painter.drawText(
                    QRectF(cx - 12, rect.bottom() + 2, 24, 15),
                    Qt.AlignmentFlag.AlignCenter,
                    f"{e.hour:02d}",
                )

        if self._hover_hour is not None and 0 <= self._hover_hour < len(self._entries):
            he = self._entries[self._hover_hour]
            tip = (
                f"{he.hour:02d}:00–{he.hour:02d}:59 Uhr • "
                f"Median: {_fmt_ms(he.median_ping_ms)} • "
                f"Jitter: {_fmt_ms(he.avg_jitter_ms)} • "
                f"Verlust: {he.loss_pct:.1f} %"
            )
            fm = QFontMetrics(font_sm)
            tw = fm.horizontalAdvance(tip) + 14
            bx = max(rect.left() + 4, min(rect.right() - tw - 4, rect.left() + (he.hour + 0.5) * col_w - tw * 0.5))
            box_rect = QRectF(bx, rect.top() + 4, tw, fm.height() + 8)
            painter.fillRect(box_rect, QColor(15, 23, 34, 235))
            painter.setPen(QPen(QColor("#475569"), 1.0))
            painter.drawRect(box_rect)
            painter.setPen(QColor("#F8FAFC"))
            painter.drawText(QPointF(bx + 7, box_rect.top() + 4 + fm.ascent()), tip)


class PingHistoryTab(QWidget):
    """Long-term Ping & Jitter analytics tab embedded inside InternetHealthDialog."""

    _RANGE_OPTIONS: tuple[tuple[str, int | None], ...] = (
        ("6h", 6),
        ("24h", 24),
        ("7T", 24 * 7),
        ("30T", 24 * 30),
        ("90T", 24 * 90),
        ("1J", 24 * 365),
        ("Alle", None),
    )

    def __init__(
        self,
        config: AppConfig,
        store: PingHistoryStore | None = None,
        *,
        on_config_changed: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.store = store
        self._on_config_changed = on_config_changed
        self._selected_hours: int | None = 24

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(60_000)
        self._refresh_timer.timeout.connect(self.refresh_data)

        self._build_ui()
        self.refresh_data()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        self.stack = QStackedWidget(self)
        self.stack.setMinimumWidth(0)
        root.addWidget(self.stack, 1)

        # --- Page 0: Opt-In Card (when disabled & no DB exists yet) ---
        optin_page = QWidget()
        optin_page.setMinimumWidth(0)
        optin_layout = QVBoxLayout(optin_page)
        optin_layout.setContentsMargins(8, 12, 8, 8)
        optin_layout.setSpacing(10)

        card = QFrame()
        card.setMinimumWidth(0)
        card.setStyleSheet(
            "QFrame { background-color: #1E2530; border: 1px solid #2D3748; "
            "border-left: 4px solid #00E5FF; border-radius: 6px; }"
        )
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(14, 12, 14, 12)
        c_lay.setSpacing(8)

        lbl_title = QLabel("Langzeitstatistik für Ping & Jitter ist noch nicht aktiviert")
        lbl_title.setWordWrap(True)
        lbl_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_title.setStyleSheet("font-size: 10.5pt; font-weight: bold; color: #F8FAFC; border: none;")

        db_path_str = str(self.store.db_path) if self.store is not None else "Konfig-Ordner/ping_history.db"
        lbl_desc = QLabel(
            "• <b>Bewusstes Opt-In:</b> Es wird erst eine lokale SQLite-Datenbank angelegt, wenn du die Aufzeichnung aktivierst.<br>"
            "• <b>Zweistufige Speicherung:</b> Die letzten <b>30 Tage</b> im 1-Minuten-Detail, danach automatische Verdichtung auf 1-Stunden-Werte (jahrelang speicherbar bei minimalem Platzbedarf).<br>"
            "• <b>Bufferbloat-Schutz:</b> Speichert zusätzlich reine Ruhelast-Werte (&lt; 40 % Auslastung), um echte Leitungsänderungen von Downloads zu trennen.<br>"
            f"• <b>Speicherort:</b> <code>{db_path_str}</code>"
        )
        lbl_desc.setWordWrap(True)
        lbl_desc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_desc.setTextFormat(Qt.TextFormat.RichText)
        lbl_desc.setStyleSheet("color: #CBD5E1; font-size: 8.6pt; border: none;")

        self.btn_enable_now = QPushButton("Langzeitmessung aktivieren")
        self.btn_enable_now.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_enable_now.clicked.connect(self._enable_recording_now)

        btn_row = QHBoxLayout()
        btn_row.addWidget(self.btn_enable_now)
        btn_row.addStretch(1)

        c_lay.addWidget(lbl_title)
        c_lay.addWidget(lbl_desc)
        c_lay.addLayout(btn_row)
        optin_layout.addWidget(card)
        optin_layout.addStretch(1)
        self.stack.addWidget(optin_page)

        # --- Page 1: Active / Existing DB View ---
        main_page = QWidget()
        main_page.setMinimumWidth(0)
        main_lay = QVBoxLayout(main_page)
        main_lay.setContentsMargins(0, 0, 0, 0)
        main_lay.setSpacing(8)

        # Paused Banner (shown when DB exists, but recording is currently paused)
        self.paused_banner = QFrame()
        self.paused_banner.setMinimumWidth(0)
        self.paused_banner.setStyleSheet(
            "QFrame { background-color: #2A2216; border: 1px solid #92400E; border-radius: 5px; }"
        )
        pb_lay = QHBoxLayout(self.paused_banner)
        pb_lay.setContentsMargins(10, 6, 10, 6)
        lbl_paused = QLabel("Aufzeichnung pausiert – bestehende Daten bleiben erhalten.")
        lbl_paused.setWordWrap(True)
        lbl_paused.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_paused.setStyleSheet("color: #FCD34D; font-size: 8.4pt; border: none;")
        self.btn_resume = QPushButton("Fortsetzen")
        self.btn_resume.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_resume.clicked.connect(self._enable_recording_now)
        pb_lay.addWidget(lbl_paused, 1)
        pb_lay.addWidget(self.btn_resume)
        self.paused_banner.setVisible(False)
        main_lay.addWidget(self.paused_banner)

        # Segment Bar (Verlauf & Profil | Störungs-Chronik) + Shared Time-Range Toolbar
        seg_row = QHBoxLayout()
        seg_row.setSpacing(4)
        self._view_seg_group = QButtonGroup(self)
        self._view_seg_group.setExclusive(True)

        self.btn_view_chart = QPushButton("Verlauf && Profil")
        self.btn_view_chart.setCheckable(True)
        self.btn_view_chart.setChecked(True)
        self.btn_view_chart.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_view_events = QPushButton("Störungs-Chronik")
        self.btn_view_events.setCheckable(True)
        self.btn_view_events.setCursor(Qt.CursorShape.PointingHandCursor)

        seg_btn_style = (
            "QPushButton { padding: 4px 10px; min-width: 0px; font-size: 8.3pt; }"
            "QPushButton:checked { background-color: #0E7490; border-color: #22D3EE; color: #FFFFFF; font-weight: bold; }"
        )
        self.btn_view_chart.setStyleSheet(seg_btn_style)
        self.btn_view_events.setStyleSheet(seg_btn_style)

        self._view_seg_group.addButton(self.btn_view_chart, 0)
        self._view_seg_group.addButton(self.btn_view_events, 1)
        self._view_seg_group.idClicked.connect(self._on_subview_changed)
        seg_row.addWidget(self.btn_view_chart)
        seg_row.addWidget(self.btn_view_events)
        seg_row.addStretch(1)
        main_lay.addLayout(seg_row)

        # Shared Range Toolbar
        tb_row = QHBoxLayout()
        tb_row.setSpacing(3)
        self._range_group = QButtonGroup(self)
        self._range_group.setExclusive(True)
        self._range_buttons: dict[int | None, QPushButton] = {}
        for idx, (label, hours) in enumerate(self._RANGE_OPTIONS):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(hours == self._selected_hours)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                "QPushButton { padding: 3px 6px; min-width: 0px; font-size: 8pt; }"
                "QPushButton:checked { background-color: #0E7490; border-color: #22D3EE; color: #FFFFFF; font-weight: bold; }"
            )
            self._range_group.addButton(btn, idx)
            self._range_buttons[hours] = btn
            tb_row.addWidget(btn)
        self._range_group.idClicked.connect(self._on_range_clicked)
        tb_row.addStretch(1)
        main_lay.addLayout(tb_row)

        self.view_stack = QStackedWidget(self)
        self.view_stack.setMinimumWidth(0)
        main_lay.addWidget(self.view_stack, 1)

        # --- Subview 0: Verlauf & Profil ---
        chart_page = QWidget()
        chart_page.setMinimumWidth(0)
        chart_lay = QVBoxLayout(chart_page)
        chart_lay.setContentsMargins(0, 0, 0, 0)
        chart_lay.setSpacing(8)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.chk_idle_only = QCheckBox("Nur Ruhelast")
        self.chk_idle_only.setToolTip(
            "Nur Ruhelast (< 40 % Auslastung): filtert Zeiten mit hoher Leitungsauslastung aus, um Bufferbloat von echten Leitungsänderungen zu trennen."
        )
        self.chk_idle_only.toggled.connect(lambda _chk: self.refresh_data())

        self.cmb_endpoint = QComboBox()
        self.cmb_endpoint.setToolTip("Nach Ping-Ziel (Endpoint) filtern.")
        self.cmb_endpoint.currentIndexChanged.connect(lambda _idx: self.refresh_data())
        self.cmb_endpoint.setVisible(False)

        self.btn_export_csv = QPushButton("CSV-Export")
        self.btn_export_csv.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_csv.setStyleSheet("QPushButton { padding: 3px 8px; font-size: 8.2pt; }")
        self.btn_export_csv.clicked.connect(self._on_export_csv)

        self.btn_delete_db = QPushButton("Löschen")
        self.btn_delete_db.setToolTip("Gespeicherte Langzeitdaten unwiderruflich löschen.")
        self.btn_delete_db.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_delete_db.setStyleSheet("QPushButton { padding: 3px 8px; font-size: 8.2pt; }")
        self.btn_delete_db.clicked.connect(self._on_delete_db)

        filter_row.addWidget(self.chk_idle_only)
        filter_row.addWidget(self.cmb_endpoint)
        filter_row.addStretch(1)
        filter_row.addWidget(self.btn_export_csv)
        filter_row.addWidget(self.btn_delete_db)
        chart_lay.addLayout(filter_row)

        overlay_row = QHBoxLayout()
        overlay_row.setSpacing(6)
        self.chk_show_lan = QPushButton("— LAN-Ping")
        self.chk_show_lan.setCheckable(True)
        self.chk_show_lan.setChecked(True)
        self.chk_show_lan.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_show_lan.setStyleSheet(
            "QPushButton { background-color: #1A222D; border: 1px solid #334155; color: #64748B; "
            "border-radius: 10px; padding: 2px 9px; font-size: 8pt; }"
            "QPushButton:checked { background-color: rgba(187, 134, 252, 0.16); "
            "border: 1px solid #BB86FC; color: #E9D5FF; font-weight: bold; }"
        )
        self.chk_show_lan.setToolTip("Zeichnet den Router-/Gateway-Ping im Graph ein (trennt Heimnetz von ISP).")
        self.chk_show_lan.toggled.connect(lambda _chk: self.refresh_data())

        self.chk_show_dns = QPushButton("⋯ DNS-Latenz")
        self.chk_show_dns.setCheckable(True)
        self.chk_show_dns.setChecked(False)
        self.chk_show_dns.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_show_dns.setStyleSheet(
            "QPushButton { background-color: #1A222D; border: 1px solid #334155; color: #64748B; "
            "border-radius: 10px; padding: 2px 9px; font-size: 8pt; }"
            "QPushButton:checked { background-color: rgba(0, 230, 118, 0.16); "
            "border: 1px solid #00E676; color: #BBF7D0; font-weight: bold; }"
        )
        self.chk_show_dns.setToolTip("Zeichnet die gemessene DNS-Antwortzeit gepunktet im Graph ein.")
        self.chk_show_dns.toggled.connect(lambda _chk: self.refresh_data())

        overlay_row.addWidget(self.chk_show_lan)
        overlay_row.addWidget(self.chk_show_dns)
        overlay_row.addStretch(1)
        chart_lay.addLayout(overlay_row)

        # 4 KPI Cards (2x2 grid so narrow dialog widths never clip horizontally)
        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(6)
        kpi_grid.setColumnStretch(0, 1)
        kpi_grid.setColumnStretch(1, 1)
        self._kpi_ping_val, self._kpi_ping_sub = self._make_kpi_card(kpi_grid, 0, 0, "Median Ping")
        self._kpi_p95_val, self._kpi_p95_sub = self._make_kpi_card(kpi_grid, 0, 1, "Ping p95 (Spitzen)")
        self._kpi_jit_val, self._kpi_jit_sub = self._make_kpi_card(kpi_grid, 1, 0, "Ø Jitter")
        self._kpi_loss_val, self._kpi_loss_sub = self._make_kpi_card(kpi_grid, 1, 1, "Paketverlust")
        chart_lay.addLayout(kpi_grid)

        # Main Dual Chart
        self.graph_widget = PingHistoryGraphWidget(self.config, self)
        chart_lay.addWidget(self.graph_widget, 1)

        # Hourly Profile Header + Widget
        lbl_profile = QLabel("Tageszeit-Profil (00–23 Uhr, lokaler Median-Ping)")
        lbl_profile.setWordWrap(True)
        lbl_profile.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_profile.setStyleSheet("color: #94A3B8; font-size: 8.2pt; font-weight: bold;")
        chart_lay.addWidget(lbl_profile)

        self.hourly_widget = HourlyProfileWidget(self.config, self)
        chart_lay.addWidget(self.hourly_widget)

        self.view_stack.addWidget(chart_page)

        # --- Subview 1: Störungs-Chronik ---
        events_page = QWidget()
        events_page.setMinimumWidth(0)
        events_lay = QVBoxLayout(events_page)
        events_lay.setContentsMargins(0, 0, 0, 0)
        events_lay.setSpacing(8)

        ev_filter_row = QHBoxLayout()
        ev_filter_row.setSpacing(6)
        self.chk_severe_only = QCheckBox("Nur Ausfälle && DNS")
        self.chk_severe_only.setToolTip("Blendet leichte Qualitätswarnungen aus und zeigt nur Ausfälle, Hänger, DNS- und LAN-Störungen.")
        self.chk_severe_only.toggled.connect(lambda _chk: self.refresh_data())

        self.btn_export_events_csv = QPushButton("Chronik-CSV")
        self.btn_export_events_csv.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_events_csv.setStyleSheet("QPushButton { padding: 3px 8px; font-size: 8.2pt; }")
        self.btn_export_events_csv.clicked.connect(self._on_export_events_csv)

        ev_filter_row.addWidget(self.chk_severe_only)
        ev_filter_row.addStretch(1)
        ev_filter_row.addWidget(self.btn_export_events_csv)
        events_lay.addLayout(ev_filter_row)

        ev_kpi_grid = QGridLayout()
        ev_kpi_grid.setSpacing(6)
        ev_kpi_grid.setColumnStretch(0, 1)
        ev_kpi_grid.setColumnStretch(1, 1)
        ev_kpi_grid.setColumnStretch(2, 1)
        self._ev_uptime_val, self._ev_uptime_sub = self._make_kpi_card(ev_kpi_grid, 0, 0, "Verfügbarkeit")
        self._ev_count_val, self._ev_count_sub = self._make_kpi_card(ev_kpi_grid, 0, 1, "Ereignisse")
        self._ev_down_val, self._ev_down_sub = self._make_kpi_card(ev_kpi_grid, 0, 2, "Ausfallzeit")
        events_lay.addLayout(ev_kpi_grid)

        self.events_list_container = QWidget()
        self.events_list_container.setMinimumWidth(0)
        self.events_list_layout = QVBoxLayout(self.events_list_container)
        self.events_list_layout.setContentsMargins(0, 0, 0, 0)
        self.events_list_layout.setSpacing(6)
        events_lay.addWidget(self.events_list_container)
        events_lay.addStretch(1)

        self.view_stack.addWidget(events_page)

        self.lbl_footer_meta = QLabel("")
        self.lbl_footer_meta.setWordWrap(True)
        self.lbl_footer_meta.setMinimumWidth(0)
        self.lbl_footer_meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_footer_meta.setStyleSheet("color: #64748B; font-size: 7.8pt;")
        main_lay.addWidget(self.lbl_footer_meta)

        self.stack.addWidget(main_page)

    @staticmethod
    def _make_kpi_card(grid: QGridLayout, row: int, col: int, title: str) -> tuple[QLabel, QLabel]:
        frame = QFrame()
        frame.setMinimumWidth(0)
        frame.setStyleSheet(
            "QFrame { background-color: #1E2530; border: 1px solid #2D3748; border-radius: 5px; }"
        )
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(2)

        lbl_t = QLabel(title)
        lbl_t.setWordWrap(True)
        lbl_t.setStyleSheet("color: #94A3B8; font-size: 7.8pt; border: none;")
        lbl_v = QLabel("–")
        lbl_v.setStyleSheet("color: #F8FAFC; font-size: 11pt; font-weight: bold; border: none;")
        lbl_s = QLabel(" ")
        lbl_s.setWordWrap(True)
        lbl_s.setStyleSheet("color: #94A3B8; font-size: 7.6pt; border: none;")
        lay.addWidget(lbl_t)
        lay.addWidget(lbl_v)
        lay.addWidget(lbl_s)
        grid.addWidget(frame, row, col)
        return lbl_v, lbl_s

    def set_active(self, active: bool) -> None:
        """Start or stop 60s on-demand refresh timer when tab becomes visible/hidden."""
        if active:
            self.refresh_data()
            if not self._refresh_timer.isActive():
                self._refresh_timer.start()
        else:
            self._refresh_timer.stop()

    def _on_subview_changed(self, idx: int) -> None:
        self.view_stack.setCurrentIndex(1 if idx == 1 else 0)
        self.refresh_data()

    def _on_range_clicked(self, idx: int) -> None:
        if 0 <= idx < len(self._RANGE_OPTIONS):
            self._selected_hours = self._RANGE_OPTIONS[idx][1]
            self.refresh_data()

    def _enable_recording_now(self) -> None:
        self.config.enable_ping_history = True
        self.config.save()
        if self.store is not None:
            self.store.configure(
                enabled=True,
                retention_days=self.config.ping_history_retention_days,
            )
        if self._on_config_changed is not None:
            self._on_config_changed()
        self.refresh_data()

    def _selected_endpoint(self) -> str | None:
        if not self.cmb_endpoint.isVisible():
            return None
        ep = self.cmb_endpoint.currentData()
        return str(ep) if ep else None

    def _sync_endpoint_combo(self) -> None:
        if self.store is None or not self.store.db_exists():
            self.cmb_endpoint.setVisible(False)
            return
        endpoints = self.store.list_endpoints()
        if len(endpoints) <= 1:
            self.cmb_endpoint.setVisible(False)
            return

        current = self.cmb_endpoint.currentData()
        self.cmb_endpoint.blockSignals(True)
        self.cmb_endpoint.clear()
        self.cmb_endpoint.addItem("Alle Ziele", "")
        for ep in endpoints:
            self.cmb_endpoint.addItem(ep, ep)
        if current:
            idx = self.cmb_endpoint.findData(current)
            if idx >= 0:
                self.cmb_endpoint.setCurrentIndex(idx)
        self.cmb_endpoint.blockSignals(False)
        self.cmb_endpoint.setVisible(True)

    @staticmethod
    def _format_delta(curr: float | None, prev: float | None) -> str:
        if curr is None or prev is None:
            return "kein Vorperioden-Vergleich"
        diff = curr - prev
        if abs(diff) < 0.15:
            return "stabil vs. Vorperiode"
        sign = "+" if diff > 0 else ""
        return f"{sign}{diff:.1f} ms vs. Vorperiode".replace(".", ",")

    def refresh_data(self) -> None:
        """Query SQLite store on demand and update KPIs, chart, and hourly profile."""
        if self.store is None:
            self.stack.setCurrentIndex(0)
            return

        has_db = self.store.db_exists()
        is_enabled = self.config.enable_ping_history or self.store.is_enabled
        if not is_enabled and not has_db:
            self.stack.setCurrentIndex(0)
            return

        self.stack.setCurrentIndex(1)
        self.paused_banner.setVisible(not is_enabled and has_db)
        self._sync_endpoint_combo()

        idle_only = self.chk_idle_only.isChecked()
        endpoint = self._selected_endpoint()
        buckets, summary = self.store.query_range(
            self._selected_hours,
            endpoint=endpoint,
            idle_only=idle_only,
        )
        hourly = self.store.query_hourly_profile(
            self._selected_hours,
            endpoint=endpoint,
            idle_only=idle_only,
        )

        self._kpi_ping_val.setText(_fmt_ms(summary.median_ping_ms))
        self._kpi_ping_sub.setText(self._format_delta(summary.median_ping_ms, summary.prev_median_ping_ms))

        self._kpi_p95_val.setText(_fmt_ms(summary.p95_ping_ms))
        if summary.min_ping_ms is not None and summary.max_ping_ms is not None:
            self._kpi_p95_sub.setText(
                f"Spanne: {summary.min_ping_ms:.0f}–{summary.max_ping_ms:.0f} ms"
            )
        else:
            self._kpi_p95_sub.setText(" ")

        self._kpi_jit_val.setText(_fmt_ms(summary.avg_jitter_ms))
        if summary.max_jitter_ms is not None:
            self._kpi_jit_sub.setText(
                f"Max: {summary.max_jitter_ms:.1f} ms".replace(".", ",")
            )
        else:
            self._kpi_jit_sub.setText(" ")

        self._kpi_loss_val.setText(f"{summary.loss_pct:.2f} %".replace(".", ","))
        self._kpi_loss_sub.setText(f"{summary.total_losses} / {summary.total_samples} Pings")

        self.graph_widget.set_data(
            buckets,
            summary.median_ping_ms,
            self._selected_hours,
            show_lan=self.chk_show_lan.isChecked(),
            show_dns=self.chk_show_dns.isChecked(),
        )
        self.hourly_widget.set_entries(hourly)

        # Refresh Chronicle subview
        events, ev_summary = self.store.query_health_events(
            self._selected_hours,
            severe_only=self.chk_severe_only.isChecked(),
        )
        self._ev_uptime_val.setText(f"{ev_summary.uptime_pct:.2f} %".replace(".", ","))
        self._ev_uptime_sub.setText(f"{ev_summary.outage_events} Ausfälle")
        self._ev_count_val.setText(str(ev_summary.total_events))
        self._ev_count_sub.setText("im Zeitraum")
        self._ev_down_val.setText(_fmt_duration(ev_summary.total_downtime_sec))
        self._ev_down_sub.setText("gesamt")
        self._render_events_list(events)

        size_str = _fmt_size(self.store.db_size_bytes())
        ret = self.config.ping_history_retention_days
        ret_str = "Unbegrenzt" if ret == 0 else f"{ret} Tage"
        self.lbl_footer_meta.setText(
            f"Datenbank: {self.store.db_path} ({size_str}) • Aufbewahrung: {ret_str} • Detail-Buckets: 30 Tage (1 Min), danach 1 Std"
        )

    def _render_events_list(self, events: list[HealthEvent]) -> None:
        while self.events_list_layout.count():
            item = self.events_list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if not events:
            empty = QLabel("Keine Störungen im gewählten Zeitraum aufgezeichnet.")
            empty.setWordWrap(True)
            empty.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            empty.setStyleSheet("color: #94A3B8; font-size: 8.6pt; padding: 12px;")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.events_list_layout.addWidget(empty)
            return

        for ev in events[:50]:
            title_base, col = _EVENT_STYLE.get(ev.status, (ev.status, "#94A3B8"))
            tag = ev.short_tag or title_base
            start_str = datetime.fromtimestamp(ev.start_ts).strftime("%d.%m. %H:%M:%S")
            end_str = (
                datetime.fromtimestamp(ev.end_ts).strftime("%H:%M:%S")
                if ev.end_ts is not None
                else "laufend"
            )
            dur_str = _fmt_duration(ev.duration_seconds())

            card = QFrame()
            card.setMinimumWidth(0)
            card.setStyleSheet(
                f"QFrame {{ background-color: #1E2530; border: 1px solid #2D3748; "
                f"border-left: 4px solid {col}; border-radius: 5px; }}"
            )
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(9, 6, 9, 6)
            c_lay.setSpacing(2)

            lbl_head = QLabel(f"{tag}  •  {start_str} – {end_str} ({dur_str})")
            lbl_head.setWordWrap(True)
            lbl_head.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lbl_head.setStyleSheet(f"color: {col}; font-weight: bold; font-size: 8.5pt; border: none;")

            lbl_reason = QLabel(ev.reason or "Keine Detailmeldung")
            lbl_reason.setWordWrap(True)
            lbl_reason.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lbl_reason.setStyleSheet("color: #CBD5E1; font-size: 8.1pt; border: none;")

            c_lay.addWidget(lbl_head)
            c_lay.addWidget(lbl_reason)
            self.events_list_layout.addWidget(card)

    def _on_export_events_csv(self) -> None:
        if self.store is None:
            return
        default_name = f"trafficbox_health_chronicle_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Störungs-Chronik als CSV exportieren",
            str(Path.home() / default_name),
            "CSV-Dateien (*.csv);;Alle Dateien (*)",
        )
        if not file_path:
            return
        count = self.store.export_events_csv(
            Path(file_path),
            self._selected_hours,
            severe_only=self.chk_severe_only.isChecked(),
        )
        QMessageBox.information(
            self,
            "CSV-Export abgeschlossen",
            f"Es wurden {count} Störungs-Einträge nach\n{file_path}\nexportiert.",
        )

    def _on_export_csv(self) -> None:
        if self.store is None:
            return
        default_name = f"trafficbox_ping_history_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Ping-Langzeitstatistik als CSV exportieren",
            str(Path.home() / default_name),
            "CSV-Dateien (*.csv);;Alle Dateien (*)",
        )
        if not file_path:
            return
        count = self.store.export_csv(
            Path(file_path),
            self._selected_hours,
            endpoint=self._selected_endpoint(),
            idle_only=self.chk_idle_only.isChecked(),
        )
        QMessageBox.information(
            self,
            "CSV-Export abgeschlossen",
            f"Es wurden {count} Datensätze nach\n{file_path}\nexportiert.",
        )

    def _on_delete_db(self) -> None:
        if self.store is None:
            return
        ans = QMessageBox.question(
            self,
            "Langzeitstatistik löschen?",
            "Möchtest du alle gespeicherten Ping- & Jitter-Langzeitdaten unwiderruflich löschen?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.store.delete_database()
        self.refresh_data()
