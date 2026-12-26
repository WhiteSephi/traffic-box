"""QPainter chart widgets for long-term Ping, Jitter, and hourly profile views."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QWidget

from src.api.ping_history import (
    NETWORK_MODE_UNKNOWN,
    NETWORK_MODE_VPN,
    HourlyProfileEntry,
    PingHistoryBucket,
    format_network_mode,
)
from src.config import AppConfig


def _fmt_ms(val: float | None, decimals: int = 1) -> str:
    if val is None:
        return "–"
    return f"{val:.{decimals}f} ms".replace(".", ",")


def _fmt_gap_duration(seconds: int) -> str:
    s = max(60, int(seconds))
    if s < 3600:
        return f"{max(1, s // 60)}m"
    if s < 86400:
        return f"{max(1, int(round(s / 3600.0)))}h"
    return f"{max(1, int(round(s / 86400.0)))}T"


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
        self._compress_gaps: bool = False
        self._normal_band: tuple[float, float] | None = None
        self._anomaly_timestamps: frozenset[int] = frozenset()
        self._baseline_median_ms: float | None = None
        self.setMinimumHeight(220)
        self.setMaximumHeight(320)
        self.setMouseTracking(True)

    def sizeHint(self) -> QSize:
        return QSize(480, 250)

    def set_data(
        self,
        buckets: list[PingHistoryBucket],
        overall_median_ms: float | None,
        hours: int | None,
        *,
        show_lan: bool = True,
        show_dns: bool = False,
        compress_gaps: bool = False,
        normal_band: tuple[float, float] | None = None,
        anomaly_timestamps: frozenset[int] | None = None,
        baseline_median_ms: float | None = None,
    ) -> None:
        self._buckets = list(buckets)
        self._overall_median_ms = overall_median_ms
        self._hours = hours
        self._show_lan = show_lan
        self._show_dns = show_dns
        self._compress_gaps = bool(compress_gaps)
        self._normal_band = normal_band
        self._anomaly_timestamps = anomaly_timestamps if anomaly_timestamps is not None else frozenset()
        self._baseline_median_ms = baseline_median_ms
        self._hover_idx = None
        self.update()

    def _compute_x_layout(
        self,
        plot_left: float,
        plot_width: float,
    ) -> tuple[list[float], list[tuple[float, float, int]]]:
        """Compute per-bucket X coordinates and optional compressed-gap markers."""
        n = len(self._buckets)
        if n == 0:
            return [], []
        if n == 1:
            return [plot_left + plot_width * 0.5], []

        t0 = self._buckets[0].bucket_ts
        t1 = self._buckets[-1].bucket_ts
        if not self._compress_gaps:
            span = max(60, t1 - t0) if t1 > t0 else max(60, self._buckets[0].bucket_seconds)
            coords = [
                plot_left + ((b.bucket_ts - t0) / float(span)) * plot_width
                for b in self._buckets
            ]
            return coords, []

        # Partition buckets into contiguous time runs separated by genuine pauses (> 5x bucket_seconds, min 5m)
        runs: list[list[int]] = [[0]]
        gap_durations: list[int] = []
        for idx in range(1, n):
            prev_b = self._buckets[idx - 1]
            curr_b = self._buckets[idx]
            dt = curr_b.bucket_ts - prev_b.bucket_ts
            gap_threshold = max(300, max(prev_b.bucket_seconds, curr_b.bucket_seconds) * 5)
            if dt > gap_threshold:
                gap_durations.append(dt)
                runs.append([idx])
            else:
                runs[-1].append(idx)

        if len(runs) <= 1:
            span = max(60, t1 - t0) if t1 > t0 else max(60, self._buckets[0].bucket_seconds)
            coords = [
                plot_left + ((b.bucket_ts - t0) / float(span)) * plot_width
                for b in self._buckets
            ]
            return coords, []

        num_gaps = len(runs) - 1
        gap_px = min(18.0, max(10.0, (plot_width * 0.25) / float(num_gaps)))
        avail_data_w = max(20.0, plot_width - num_gaps * gap_px)

        # Weight each run by its real duration (with a floor of one bucket so 1-point runs stay visible)
        run_weights: list[float] = []
        for run in runs:
            b_first = self._buckets[run[0]]
            b_last = self._buckets[run[-1]]
            dur = max(float(b_first.bucket_seconds), float(b_last.bucket_ts - b_first.bucket_ts + b_last.bucket_seconds))
            run_weights.append(dur)
        total_weight = sum(run_weights) or 1.0

        coords = [plot_left] * n
        compressed_gaps: list[tuple[float, float, int]] = []
        cursor_x = plot_left
        for r_idx, run in enumerate(runs):
            seg_w = (run_weights[r_idx] / total_weight) * avail_data_w
            if len(run) == 1:
                coords[run[0]] = cursor_x + seg_w * 0.5
            else:
                seg_t0 = self._buckets[run[0]].bucket_ts
                seg_t1 = self._buckets[run[-1]].bucket_ts
                seg_span = max(1.0, float(seg_t1 - seg_t0))
                for i in run:
                    frac = (self._buckets[i].bucket_ts - seg_t0) / seg_span
                    coords[i] = cursor_x + frac * seg_w
            cursor_x += seg_w
            if r_idx < num_gaps:
                compressed_gaps.append((cursor_x, cursor_x + gap_px, gap_durations[r_idx]))
                cursor_x += gap_px

        return coords, compressed_gaps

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

        x_coords, _ = self._compute_x_layout(plot_left, plot_right - plot_left)
        idx = min(range(len(x_coords)), key=lambda i: abs(x_coords[i] - x))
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
        x_coords, compressed_gaps = self._compute_x_layout(ping_rect.left(), ping_rect.width())
        x_by_ts = {b.bucket_ts: x_coords[i] for i, b in enumerate(self._buckets)}

        def _x_for(ts: int) -> float:
            if ts in x_by_ts:
                return x_by_ts[ts]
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

        # Optional baseline normal range band (p10-p90)
        if self._normal_band is not None:
            nb_low, nb_high = self._normal_band
            if nb_high > nb_low:
                y_nb_top = _y_ping(nb_high)
                y_nb_bot = _y_ping(nb_low)
                if y_nb_bot > y_nb_top:
                    painter.fillRect(
                        QRectF(ping_rect.left() + 1, y_nb_top, ping_rect.width() - 2, y_nb_bot - y_nb_top),
                        QColor(56, 189, 248, 22),
                    )

        # Draw segments broken on time gaps (> 2.2 * bucket_seconds) or 100% loss
        segments: list[list[PingHistoryBucket]] = []
        current_seg: list[PingHistoryBucket] = []
        for _idx, b in enumerate(self._buckets):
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

        # Anomaly rings on median points significantly above personal baseline
        if self._anomaly_timestamps:
            anom_pen = QPen(QColor("#FFAB00"), 1.6)
            painter.setPen(anom_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for b in self._buckets:
                if b.bucket_ts in self._anomaly_timestamps and b.ping_median is not None:
                    ax = _x_for(b.bucket_ts)
                    ay = _y_ping(b.ping_median)
                    painter.drawEllipse(QPointF(ax, ay), 3.5, 3.5)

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

        # Compressed gap indicators (subtle shaded pause band + dashed separator + duration)
        if compressed_gaps:
            gap_bg = QColor(8, 12, 18, 165)
            gap_pen = QPen(QColor("#475569"), 1.0, Qt.PenStyle.DashLine)
            gap_font = QFont(font_sm)
            gap_font.setPointSize(7)
            gap_fm = QFontMetrics(gap_font)
            for gx0, gx1, gap_sec in compressed_gaps:
                gw = max(1.0, gx1 - gx0)
                gmid = (gx0 + gx1) * 0.5
                painter.fillRect(QRectF(gx0, ping_rect.top() + 1, gw, ping_rect.height() - 2), gap_bg)
                painter.fillRect(QRectF(gx0, jit_rect.top() + 1, gw, jit_rect.height() - 2), gap_bg)
                painter.setPen(gap_pen)
                painter.drawLine(QPointF(gmid, ping_rect.top() + 1), QPointF(gmid, ping_rect.bottom() - 1))
                painter.drawLine(QPointF(gmid, jit_rect.top() + 1), QPointF(gmid, jit_rect.bottom() - 1))
                gap_lbl = _fmt_gap_duration(gap_sec)
                if gw >= 12.0 and gap_fm.horizontalAdvance(gap_lbl) <= gw + 6.0:
                    painter.save()
                    painter.setFont(gap_font)
                    painter.setPen(QColor("#64748B"))
                    painter.drawText(
                        QRectF(gmid - 14.0, ping_rect.bottom() - 14.0, 28.0, 12.0),
                        Qt.AlignmentFlag.AlignCenter,
                        gap_lbl,
                    )
                    painter.restore()

        # Inline legends (drawn after curves/bars so spikes never obscure them)
        ping_legend: list[tuple[str, QColor, Qt.PenStyle | None, str]] = [
            ("line", ping_col, Qt.PenStyle.SolidLine, "Ping"),
            ("band", band_col, None, "Min–p95"),
        ]
        if self._overall_median_ms is not None:
            ping_legend.append(
                ("line", QColor(255, 255, 255, 160), Qt.PenStyle.DashLine, f"Ø {_fmt_ms(self._overall_median_ms)}")
            )
        if self._show_lan:
            ping_legend.append(("line", QColor("#BB86FC"), Qt.PenStyle.SolidLine, "LAN"))
        if self._show_dns:
            ping_legend.append(("line", QColor("#00E676"), Qt.PenStyle.DotLine, "DNS"))
        if any(b.loss_count > 0 for b in self._buckets):
            ping_legend.append(("dot", QColor("#FF5252"), None, "Verlust"))

        self._draw_inline_legend(painter, ping_rect, ping_legend, font_sm, left_reserved=48.0)
        self._draw_inline_legend(
            painter,
            jit_rect,
            [("bar", jit_fill, None, "Ø Jitter")],
            font_sm,
            left_reserved=54.0,
        )

        # X-axis timestamps
        painter.setPen(QColor("#94A3B8"))
        fmt = "%H:%M" if (self._hours is not None and self._hours <= 48) else "%d.%m. %H:%M"
        ticks = 5
        for i in range(ticks):
            frac = i / float(ticks - 1)
            tx = ping_rect.left() + frac * ping_rect.width()
            if compressed_gaps:
                nearest_idx = min(range(len(x_coords)), key=lambda k: abs(x_coords[k] - tx))
                ts = self._buckets[nearest_idx].bucket_ts
            else:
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
            mode_suffix = (
                f" • {format_network_mode(hb.network_mode)}"
                if hb.network_mode and hb.network_mode != NETWORK_MODE_UNKNOWN
                else ""
            )
            tooltip_rows: list[tuple[QColor | None, str]] = [
                (None, f"{ts_str} ({hb.endpoint}{mode_suffix})"),
                (
                    ping_col,
                    f"Ping: {_fmt_ms(hb.ping_median)} (Min {_fmt_ms(hb.ping_min)} / p95 {_fmt_ms(hb.ping_p95)})",
                ),
            ]
            if hb.lan_ping_median is not None:
                lan_lbl = "FRITZ!Box (VPN)" if hb.network_mode == NETWORK_MODE_VPN else "LAN-Ping"
                tooltip_rows.append((QColor("#BB86FC"), f"{lan_lbl}: {_fmt_ms(hb.lan_ping_median)}"))
            if hb.dns_median is not None:
                tooltip_rows.append((QColor("#00E676"), f"DNS-Latenz: {_fmt_ms(hb.dns_median)}"))
            if (
                hb.bucket_ts in self._anomaly_timestamps
                and hb.ping_median is not None
                and self._baseline_median_ms is not None
            ):
                delta = hb.ping_median - self._baseline_median_ms
                tooltip_rows.append(
                    (
                        QColor("#FFAB00"),
                        f"⚠ Ausreißer: +{delta:.1f} ms über Normalwert".replace(".", ","),
                    )
                )
            tooltip_rows.append(
                (jit_col, f"Jitter: {_fmt_ms(hb.jitter_avg)} (p95 {_fmt_ms(hb.jitter_p95)})")
            )
            loss_col_tip = QColor("#FF5252") if hb.loss_count > 0 else QColor("#94A3B8")
            tooltip_rows.append(
                (
                    loss_col_tip,
                    f"Verlust: {hb.loss_pct:.1f} % ({hb.loss_count}/{hb.sample_count}) • Last: {hb.avg_util_pct:.0f} %",
                )
            )

            fm = QFontMetrics(font_sm)
            max_line_w = max(
                fm.horizontalAdvance(text) + (12 if col is not None else 0)
                for col, text in tooltip_rows
            )
            box_w = max_line_w + 16
            box_h = len(tooltip_rows) * (fm.height() + 2) + 10
            bx = hx + 10.0
            if bx + box_w > ping_rect.right():
                bx = hx - box_w - 10.0
            by = ping_rect.top() + 6.0

            box_rect = QRectF(bx, by, box_w, box_h)
            painter.fillRect(box_rect, QColor(15, 23, 34, 230))
            painter.setPen(QPen(QColor("#475569"), 1.0))
            painter.drawRect(box_rect)
            ty = by + 6.0
            for col, text in tooltip_rows:
                text_x = bx + 8.0
                if col is not None:
                    sq_y = ty + (fm.height() - 6.0) * 0.5
                    painter.fillRect(QRectF(text_x, sq_y, 6.0, 6.0), col)
                    text_x += 12.0
                painter.setPen(QColor("#F8FAFC"))
                painter.drawText(QPointF(text_x, ty + fm.ascent()), text)
                ty += fm.height() + 2

    @staticmethod
    def _draw_inline_legend(
        painter: QPainter,
        rect: QRectF,
        items: list[tuple[str, QColor, Qt.PenStyle | None, str]],
        font: QFont,
        *,
        left_reserved: float = 48.0,
    ) -> None:
        """Draw a compact color-coded inline legend in the top-right corner of a chart panel."""
        if not items:
            return
        max_avail = rect.width() - left_reserved - 8.0
        if max_avail < 40.0:
            return

        fm = QFontMetrics(font)
        sample_w = 12.0
        gap_sample_text = 4.0
        gap_items = 9.0
        pad_x = 7.0
        pad_y = 3.0

        def _calc_width(subset: list[tuple[str, QColor, Qt.PenStyle | None, str]]) -> float:
            if not subset:
                return 0.0
            inner = sum(sample_w + gap_sample_text + fm.horizontalAdvance(lbl) for _, _, _, lbl in subset)
            inner += gap_items * (len(subset) - 1)
            return inner + 2.0 * pad_x

        visible = list(items)
        while visible and _calc_width(visible) > max_avail:
            visible.pop()
        if not visible:
            return

        box_w = _calc_width(visible)
        box_h = fm.height() + 2.0 * pad_y
        bx = rect.right() - box_w - 6.0
        by = rect.top() + 4.0
        pill_rect = QRectF(bx, by, box_w, box_h)

        painter.save()
        painter.setPen(QPen(QColor("#2D3748"), 1.0))
        painter.setBrush(QColor(15, 23, 34, 195))
        painter.drawRoundedRect(pill_rect, 3.0, 3.0)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        cx = bx + pad_x
        mid_y = by + box_h * 0.5
        text_y = by + pad_y + fm.ascent()
        for kind, col, pen_style, label in visible:
            if kind == "line":
                pen = QPen(col, 1.8, pen_style or Qt.PenStyle.SolidLine)
                painter.setPen(pen)
                painter.drawLine(QPointF(cx, mid_y), QPointF(cx + sample_w, mid_y))
            elif kind == "band":
                band_draw = QColor(col)
                band_draw.setAlpha(max(90, col.alpha()))
                painter.fillRect(QRectF(cx, mid_y - 3.5, sample_w, 7.0), band_draw)
            elif kind == "bar":
                painter.fillRect(QRectF(cx + 2.0, mid_y - 4.0, 3.0, 8.0), col)
                painter.fillRect(QRectF(cx + 6.5, mid_y - 2.0, 3.0, 6.0), col)
            elif kind == "dot":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(col)
                painter.drawEllipse(QPointF(cx + sample_w * 0.5, mid_y), 2.8, 2.8)
                painter.setBrush(Qt.BrushStyle.NoBrush)

            painter.setPen(QColor("#CBD5E1"))
            painter.drawText(QPointF(cx + sample_w + gap_sample_text, text_y), label)
            cx += sample_w + gap_sample_text + fm.horizontalAdvance(label) + gap_items

        painter.restore()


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
