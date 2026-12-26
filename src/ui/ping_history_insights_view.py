"""UI widget rendering long-term Ping quality score, insights, anomaly windows, and mode comparison."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.api.ping_history_insights import (
    AnomalyWindow,
    InsightItem,
    NetworkModeComparison,
    PingHistoryInsightsReport,
    SubScore,
)

_SEVERITY_COLORS: dict[str, str] = {
    "ok": "#00E676",
    "info": "#38BDF8",
    "warn": "#FFAB00",
    "crit": "#FF5252",
}


def _fmt_ms(val: float | None, decimals: int = 1) -> str:
    if val is None:
        return "–"
    return f"{val:.{decimals}f} ms".replace(".", ",")


def _fmt_ratio(val: float) -> str:
    return f"{val:.1f}×".replace(".", ",")


def _clear_layout(layout: QVBoxLayout | QGridLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.deleteLater()


class PingHistoryInsightsWidget(QWidget):
    """Self-contained analysis subview displaying score, insights, anomalies, and network comparison."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumWidth(0)
        self._build_ui()

    def _build_ui(self) -> None:
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(0, 0, 0, 0)
        self._root.setSpacing(8)

        # Insufficient data card
        self._empty_card = QFrame()
        self._empty_card.setMinimumWidth(0)
        self._empty_card.setStyleSheet(
            "QFrame { background-color: #1E2530; border: 1px solid #2D3748; "
            "border-left: 4px solid #38BDF8; border-radius: 6px; }"
        )
        e_lay = QVBoxLayout(self._empty_card)
        e_lay.setContentsMargins(12, 10, 12, 10)
        self._lbl_empty = QLabel(
            "Noch zu wenige Messwerte im gewählten Zeitraum für eine belastbare Analyse "
            "(mindestens 5 Minuten-Buckets erforderlich)."
        )
        self._lbl_empty.setWordWrap(True)
        self._lbl_empty.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._lbl_empty.setStyleSheet("color: #CBD5E1; font-size: 8.5pt; border: none;")
        e_lay.addWidget(self._lbl_empty)
        self._root.addWidget(self._empty_card)

        # Score card
        self._score_card = QFrame()
        self._score_card.setMinimumWidth(0)
        self._score_card.setStyleSheet(
            "QFrame { background-color: #1E2530; border: 1px solid #2D3748; border-radius: 6px; }"
        )
        sc_lay = QVBoxLayout(self._score_card)
        sc_lay.setContentsMargins(10, 8, 10, 8)
        sc_lay.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)

        self.lbl_grade_badge = QLabel("–")
        self.lbl_grade_badge.setFixedSize(50, 50)
        self.lbl_grade_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_grade_badge.setStyleSheet(
            "background-color: #141922; border: 2px solid #94A3B8; "
            "border-radius: 8px; color: #94A3B8; font-size: 16pt; font-weight: bold;"
        )
        top_row.addWidget(self.lbl_grade_badge)

        meta_col = QVBoxLayout()
        meta_col.setSpacing(2)
        self.lbl_score_title = QLabel("Leitungs-Score: – / 100")
        self.lbl_score_title.setMinimumWidth(0)
        self.lbl_score_title.setWordWrap(True)
        self.lbl_score_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_score_title.setStyleSheet("color: #F8FAFC; font-size: 10.5pt; font-weight: bold; border: none;")
        self.lbl_verdict = QLabel("")
        self.lbl_verdict.setWordWrap(True)
        self.lbl_verdict.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_verdict.setStyleSheet("color: #CBD5E1; font-size: 8.2pt; border: none;")
        self.lbl_baseline_meta = QLabel("")
        self.lbl_baseline_meta.setWordWrap(True)
        self.lbl_baseline_meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_baseline_meta.setStyleSheet("color: #94A3B8; font-size: 7.8pt; border: none;")
        meta_col.addWidget(self.lbl_score_title)
        meta_col.addWidget(self.lbl_verdict)
        meta_col.addWidget(self.lbl_baseline_meta)
        top_row.addLayout(meta_col, 1)
        sc_lay.addLayout(top_row)

        self._sub_grid = QGridLayout()
        self._sub_grid.setSpacing(6)
        self._sub_grid.setColumnStretch(0, 1)
        self._sub_grid.setColumnStretch(1, 1)
        sc_lay.addLayout(self._sub_grid)
        self._root.addWidget(self._score_card)

        # Insights section
        self._lbl_insights_hdr = QLabel("Auffälligkeiten & Insights")
        self._lbl_insights_hdr.setMinimumWidth(0)
        self._lbl_insights_hdr.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._lbl_insights_hdr.setStyleSheet("color: #94A3B8; font-size: 8.2pt; font-weight: bold;")
        self._root.addWidget(self._lbl_insights_hdr)

        self._insights_container = QWidget()
        self._insights_container.setMinimumWidth(0)
        self._insights_layout = QVBoxLayout(self._insights_container)
        self._insights_layout.setContentsMargins(0, 0, 0, 0)
        self._insights_layout.setSpacing(5)
        self._root.addWidget(self._insights_container)

        # Anomaly windows section
        self._lbl_anom_hdr = QLabel("Top-Ausreißer-Phasen")
        self._lbl_anom_hdr.setMinimumWidth(0)
        self._lbl_anom_hdr.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._lbl_anom_hdr.setStyleSheet("color: #94A3B8; font-size: 8.2pt; font-weight: bold;")
        self._root.addWidget(self._lbl_anom_hdr)

        self._anom_container = QWidget()
        self._anom_container.setMinimumWidth(0)
        self._anom_layout = QVBoxLayout(self._anom_container)
        self._anom_layout.setContentsMargins(0, 0, 0, 0)
        self._anom_layout.setSpacing(4)
        self._root.addWidget(self._anom_container)

        # Network comparison section
        self._lbl_cmp_hdr = QLabel("Netzwerk-Vergleich")
        self._lbl_cmp_hdr.setMinimumWidth(0)
        self._lbl_cmp_hdr.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._lbl_cmp_hdr.setStyleSheet("color: #94A3B8; font-size: 8.2pt; font-weight: bold;")
        self._root.addWidget(self._lbl_cmp_hdr)

        self._cmp_card = QFrame()
        self._cmp_card.setMinimumWidth(0)
        self._cmp_card.setStyleSheet(
            "QFrame { background-color: #1E2530; border: 1px solid #2D3748; border-radius: 6px; }"
        )
        cmp_outer = QVBoxLayout(self._cmp_card)
        cmp_outer.setContentsMargins(8, 6, 8, 6)
        cmp_outer.setSpacing(4)
        self._cmp_grid = QGridLayout()
        self._cmp_grid.setSpacing(4)
        self._cmp_grid.setColumnStretch(0, 2)
        for c in range(1, 5):
            self._cmp_grid.setColumnStretch(c, 1)
        cmp_outer.addLayout(self._cmp_grid)
        self._lbl_vpn_overhead = QLabel("")
        self._lbl_vpn_overhead.setWordWrap(True)
        self._lbl_vpn_overhead.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._lbl_vpn_overhead.setStyleSheet("color: #38BDF8; font-size: 7.9pt; border: none;")
        cmp_outer.addWidget(self._lbl_vpn_overhead)
        self._root.addWidget(self._cmp_card)

        self._root.addStretch(1)

    def set_report(self, report: PingHistoryInsightsReport) -> None:
        """Populate score card, insights, anomaly list, and network comparison table."""
        has_data = report.has_enough_data
        self._empty_card.setVisible(not has_data)
        self._score_card.setVisible(has_data)
        self._lbl_insights_hdr.setVisible(has_data)
        self._insights_container.setVisible(has_data)

        if has_data:
            self.lbl_grade_badge.setText(report.grade)
            self.lbl_grade_badge.setStyleSheet(
                f"background-color: #141922; border: 2px solid {report.grade_color}; "
                f"border-radius: 8px; color: {report.grade_color}; font-size: 16pt; font-weight: bold;"
            )
            self.lbl_score_title.setText(f"Leitungs-Score: {report.overall_score} / 100")
            self.lbl_verdict.setText(report.verdict)

            b = report.baseline
            if b.p10_ms is not None and b.p90_ms is not None and b.upper_anomaly_ms is not None:
                self.lbl_baseline_meta.setText(
                    f"Normalbereich (p10–p90): {_fmt_ms(b.p10_ms)} – {_fmt_ms(b.p90_ms)} • "
                    f"Ausreißer ab > {_fmt_ms(b.upper_anomaly_ms)}"
                )
            else:
                self.lbl_baseline_meta.setText("")

            self._render_sub_scores(report.sub_scores)
            self._render_insights(report.insights)

        show_anom = has_data and bool(report.anomaly_windows)
        self._lbl_anom_hdr.setVisible(show_anom)
        self._anom_container.setVisible(show_anom)
        if show_anom:
            self._render_anomalies(report.anomaly_windows)

        show_cmp = len(report.network_comparisons) >= 2
        self._lbl_cmp_hdr.setVisible(show_cmp)
        self._cmp_card.setVisible(show_cmp)
        if show_cmp:
            self._render_comparisons(report.network_comparisons, report.vpn_overhead_ms)

        self.updateGeometry()

    def _render_sub_scores(self, sub_scores: list[SubScore]) -> None:
        _clear_layout(self._sub_grid)
        for idx, sub in enumerate(sub_scores[:4]):
            row, col = divmod(idx, 2)
            box = QFrame()
            box.setMinimumWidth(0)
            box.setStyleSheet(
                "QFrame { background-color: #141922; border: 1px solid #2D3748; border-radius: 5px; }"
            )
            lay = QVBoxLayout(box)
            lay.setContentsMargins(7, 5, 7, 5)
            lay.setSpacing(3)

            head = QHBoxLayout()
            head.setSpacing(4)
            lbl_n = QLabel(sub.label)
            lbl_n.setMinimumWidth(0)
            lbl_n.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lbl_n.setStyleSheet("color: #E2E8F0; font-size: 7.9pt; font-weight: 600; border: none;")
            lbl_s = QLabel(str(sub.score))
            lbl_s.setStyleSheet(f"color: {sub.status_color}; font-size: 8.2pt; font-weight: bold; border: none;")
            head.addWidget(lbl_n, 1)
            head.addWidget(lbl_s)
            lay.addLayout(head)

            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(sub.score)
            bar.setTextVisible(False)
            bar.setMinimumWidth(0)
            bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            bar.setFixedHeight(5)
            bar.setStyleSheet(
                "QProgressBar { background-color: #232B38; border: none; border-radius: 2px; }"
                f"QProgressBar::chunk {{ background-color: {sub.status_color}; border-radius: 2px; }}"
            )
            lay.addWidget(bar)

            lbl_d = QLabel(sub.detail)
            lbl_d.setWordWrap(True)
            lbl_d.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lbl_d.setStyleSheet("color: #94A3B8; font-size: 7.4pt; border: none;")
            lay.addWidget(lbl_d)

            self._sub_grid.addWidget(box, row, col)

    def _render_insights(self, insights: list[InsightItem]) -> None:
        _clear_layout(self._insights_layout)
        for item in insights:
            col = _SEVERITY_COLORS.get(item.severity, "#38BDF8")
            card = QFrame()
            card.setMinimumWidth(0)
            card.setStyleSheet(
                f"QFrame {{ background-color: #1E2530; border: 1px solid #2D3748; "
                f"border-left: 4px solid {col}; border-radius: 5px; }}"
            )
            lay = QVBoxLayout(card)
            lay.setContentsMargins(9, 5, 9, 5)
            lay.setSpacing(2)

            lbl_t = QLabel(item.title)
            lbl_t.setWordWrap(True)
            lbl_t.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lbl_t.setStyleSheet(f"color: {col}; font-size: 8.3pt; font-weight: bold; border: none;")

            lbl_d = QLabel(item.detail)
            lbl_d.setWordWrap(True)
            lbl_d.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lbl_d.setStyleSheet("color: #CBD5E1; font-size: 7.9pt; border: none;")

            lay.addWidget(lbl_t)
            lay.addWidget(lbl_d)
            self._insights_layout.addWidget(card)

    def _render_anomalies(self, windows: list[AnomalyWindow]) -> None:
        _clear_layout(self._anom_layout)
        for w in windows:
            start_str = datetime.fromtimestamp(w.start_ts).strftime("%d.%m. %H:%M")
            end_str = datetime.fromtimestamp(w.end_ts).strftime("%H:%M")
            cause = "LAN/WLAN" if w.likely_lan else "ISP/Strecke"
            cause_col = "#BB86FC" if w.likely_lan else "#FFAB00"

            row_frame = QFrame()
            row_frame.setMinimumWidth(0)
            row_frame.setStyleSheet(
                f"QFrame {{ background-color: #1E2530; border: 1px solid #2D3748; "
                f"border-left: 3px solid {cause_col}; border-radius: 4px; }}"
            )
            lay = QVBoxLayout(row_frame)
            lay.setContentsMargins(8, 4, 8, 4)
            lay.setSpacing(1)
            lbl = QLabel(
                f"<b>{start_str}–{end_str}</b>  •  Peak <b>{_fmt_ms(w.peak_ms)}</b> "
                f"({_fmt_ratio(w.ratio)} über {_fmt_ms(w.baseline_ms)})  •  "
                f"<span style='color:{cause_col};'>{cause}</span>"
            )
            lbl.setTextFormat(Qt.TextFormat.RichText)
            lbl.setWordWrap(True)
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lbl.setStyleSheet("color: #E2E8F0; font-size: 7.9pt; border: none;")
            lay.addWidget(lbl)
            self._anom_layout.addWidget(row_frame)

    def _render_comparisons(
        self,
        comparisons: list[NetworkModeComparison],
        vpn_overhead_ms: float | None,
    ) -> None:
        _clear_layout(self._cmp_grid)
        headers = ("Netz", "Median", "p95", "Jitter", "Verlust")
        for c, title in enumerate(headers):
            lbl = QLabel(title)
            lbl.setMinimumWidth(0)
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lbl.setStyleSheet("color: #94A3B8; font-size: 7.6pt; font-weight: bold; border: none;")
            lbl.setAlignment(Qt.AlignmentFlag.AlignLeft if c == 0 else Qt.AlignmentFlag.AlignRight)
            self._cmp_grid.addWidget(lbl, 0, c)

        for r, cmp in enumerate(comparisons, start=1):
            vals = (
                cmp.label,
                _fmt_ms(cmp.median_ping_ms),
                _fmt_ms(cmp.p95_ping_ms),
                _fmt_ms(cmp.avg_jitter_ms),
                f"{cmp.loss_pct:.2f} %".replace(".", ","),
            )
            for c, val in enumerate(vals):
                lbl = QLabel(val)
                lbl.setMinimumWidth(0)
                lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                lbl.setStyleSheet(
                    "color: #F8FAFC; font-size: 7.9pt; font-weight: 600; border: none;"
                    if c == 0
                    else "color: #CBD5E1; font-size: 7.9pt; border: none;"
                )
                lbl.setAlignment(Qt.AlignmentFlag.AlignLeft if c == 0 else Qt.AlignmentFlag.AlignRight)
                self._cmp_grid.addWidget(lbl, r, c)

        if vpn_overhead_ms is not None:
            sign = "+" if vpn_overhead_ms >= 0 else ""
            self._lbl_vpn_overhead.setText(
                f"Realer VPN-Overhead gegenüber Heimnetz: {sign}{_fmt_ms(vpn_overhead_ms)}"
            )
            self._lbl_vpn_overhead.setVisible(True)
        else:
            self._lbl_vpn_overhead.setVisible(False)
