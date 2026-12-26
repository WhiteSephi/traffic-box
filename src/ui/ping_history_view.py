"""Long-term Ping & Jitter statistics tab embedded inside InternetHealthDialog."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QTimer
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
    QVBoxLayout,
    QWidget,
)

from src.api.ping_history import (
    NETWORK_MODE_UNKNOWN,
    HealthChronicleSummary,
    HealthEvent,
    PingHistoryStore,
    PingHistorySummary,
    format_network_mode,
)
from src.api.ping_history_insights import compute_ping_insights
from src.config import AppConfig
from src.ui.ping_history_charts import (
    HourlyProfileWidget,
    PingHistoryGraphWidget,
    _fmt_ms,
)
from src.ui.ping_history_insights_view import PingHistoryInsightsWidget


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


def _fmt_size(size_bytes: int) -> str:
    if size_bytes <= 0:
        return "0 KB"
    if size_bytes < 1024 * 1024:
        return f"{max(1, size_bytes // 1024)} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB".replace(".", ",")


class _AdaptiveStackedWidget(QWidget):
    """Drop-in stacked container using QVBoxLayout so hidden pages contribute zero height."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pages: list[QWidget] = []
        self._current_index: int = -1
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)

    def addWidget(self, w: QWidget) -> int:
        idx = len(self._pages)
        self._pages.append(w)
        self._layout.addWidget(w)
        if self._current_index < 0:
            self._current_index = 0
            w.show()
        else:
            w.hide()
        self.updateGeometry()
        return idx

    def count(self) -> int:
        return len(self._pages)

    def currentIndex(self) -> int:
        return self._current_index

    def currentWidget(self) -> QWidget | None:
        if 0 <= self._current_index < len(self._pages):
            return self._pages[self._current_index]
        return None

    def widget(self, index: int) -> QWidget | None:
        if 0 <= index < len(self._pages):
            return self._pages[index]
        return None

    def setCurrentIndex(self, index: int) -> None:
        if not (0 <= index < len(self._pages)):
            return
        self._current_index = index
        for i, page in enumerate(self._pages):
            page.setVisible(i == index)
        self.updateGeometry()
        parent = self.parentWidget()
        if parent is not None:
            parent.updateGeometry()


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

        self.stack = _AdaptiveStackedWidget(self)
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

        self.btn_view_chart = QPushButton("Verlauf")
        self.btn_view_chart.setToolTip("Verlauf & Tageszeit-Profil")
        self.btn_view_chart.setCheckable(True)
        self.btn_view_chart.setChecked(True)
        self.btn_view_chart.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_view_events = QPushButton("Chronik")
        self.btn_view_events.setToolTip("Störungs-Chronik & Verfügbarkeit")
        self.btn_view_events.setCheckable(True)
        self.btn_view_events.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_view_analysis = QPushButton("Analyse")
        self.btn_view_analysis.setToolTip("Leitungs-Score, Ausreißer & Netzwerk-Vergleich")
        self.btn_view_analysis.setCheckable(True)
        self.btn_view_analysis.setCursor(Qt.CursorShape.PointingHandCursor)

        seg_btn_style = (
            "QPushButton { padding: 4px 9px; min-width: 0px; font-size: 8.2pt; font-weight: 600; }"
            "QPushButton:checked { background-color: #0E7490; border-color: #22D3EE; color: #FFFFFF; }"
        )
        self.btn_view_chart.setStyleSheet(seg_btn_style)
        self.btn_view_events.setStyleSheet(seg_btn_style)
        self.btn_view_analysis.setStyleSheet(seg_btn_style)

        self._view_seg_group.addButton(self.btn_view_chart, 0)
        self._view_seg_group.addButton(self.btn_view_events, 1)
        self._view_seg_group.addButton(self.btn_view_analysis, 2)
        self._view_seg_group.idClicked.connect(self._on_subview_changed)
        seg_row.addWidget(self.btn_view_chart)
        seg_row.addWidget(self.btn_view_events)
        seg_row.addWidget(self.btn_view_analysis)
        seg_row.addStretch(1)

        self.cmb_network_mode = QComboBox()
        self.cmb_network_mode.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.cmb_network_mode.setMinimumContentsLength(10)
        self.cmb_network_mode.setMinimumWidth(0)
        self.cmb_network_mode.setToolTip(
            "Nach Netzwerk-Kontext filtern (Heimnetz, Unterwegs / Homespot, VPN / Tunnel)."
        )
        self.cmb_network_mode.currentIndexChanged.connect(lambda _idx: self.refresh_data())
        self.cmb_network_mode.setVisible(False)
        seg_row.addWidget(self.cmb_network_mode)
        main_lay.addLayout(seg_row)

        # Shared Range Toolbar + Endpoint filter + CSV-Export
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
                "QPushButton { padding: 3px 8px; min-width: 0px; font-size: 8pt; font-weight: 600; }"
                "QPushButton:checked { background-color: #0E7490; border-color: #22D3EE; color: #FFFFFF; }"
            )
            self._range_group.addButton(btn, idx)
            self._range_buttons[hours] = btn
            tb_row.addWidget(btn)
        self._range_group.idClicked.connect(self._on_range_clicked)
        tb_row.addStretch(1)

        self.cmb_endpoint = QComboBox()
        self.cmb_endpoint.setToolTip("Nach Ping-Ziel (Endpoint) filtern.")
        self.cmb_endpoint.currentIndexChanged.connect(lambda _idx: self.refresh_data())
        self.cmb_endpoint.setVisible(False)
        tb_row.addWidget(self.cmb_endpoint)
        main_lay.addLayout(tb_row)

        self.view_stack = _AdaptiveStackedWidget(self)
        self.view_stack.setMinimumWidth(0)
        main_lay.addWidget(self.view_stack, 1)

        # --- Subview 0: Verlauf & Profil ---
        chart_page = QWidget()
        chart_page.setMinimumWidth(0)
        chart_lay = QVBoxLayout(chart_page)
        chart_lay.setContentsMargins(0, 0, 0, 0)
        chart_lay.setSpacing(8)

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

        # Overlay, Filter & Export row directly above the graph
        overlay_row = QHBoxLayout()
        overlay_row.setSpacing(5)
        self.chk_show_lan = QPushButton("— LAN")
        self.chk_show_lan.setCheckable(True)
        self.chk_show_lan.setChecked(True)
        self.chk_show_lan.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_show_lan.setStyleSheet(
            "QPushButton { background-color: #1A222D; border: 1px solid #334155; color: #64748B; "
            "border-radius: 10px; padding: 3px 8px; min-width: 0px; font-size: 8pt; font-weight: 600; }"
            "QPushButton:checked { background-color: rgba(187, 134, 252, 0.16); "
            "border: 1px solid #BB86FC; color: #E9D5FF; }"
        )
        self.chk_show_lan.setToolTip("LAN-Ping: Zeichnet den Router-/Gateway-Ping im Graph ein (trennt Heimnetz von ISP).")
        self.chk_show_lan.toggled.connect(lambda _chk: self.refresh_data())

        self.chk_show_dns = QPushButton("⋯ DNS")
        self.chk_show_dns.setCheckable(True)
        self.chk_show_dns.setChecked(False)
        self.chk_show_dns.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_show_dns.setStyleSheet(
            "QPushButton { background-color: #1A222D; border: 1px solid #334155; color: #64748B; "
            "border-radius: 10px; padding: 3px 8px; min-width: 0px; font-size: 8pt; font-weight: 600; }"
            "QPushButton:checked { background-color: rgba(0, 230, 118, 0.16); "
            "border: 1px solid #00E676; color: #BBF7D0; }"
        )
        self.chk_show_dns.setToolTip("DNS-Latenz: Zeichnet die gemessene DNS-Antwortzeit gepunktet im Graph ein.")
        self.chk_show_dns.toggled.connect(lambda _chk: self.refresh_data())

        self.chk_idle_only = QCheckBox("Nur Ruhelast")
        self.chk_idle_only.setToolTip(
            "Nur Ruhelast (< 40 % Auslastung): filtert Zeiten mit hoher Leitungsauslastung aus, um Bufferbloat von echten Leitungsänderungen zu trennen."
        )
        self.chk_idle_only.toggled.connect(lambda _chk: self.refresh_data())

        self.chk_compress_gaps = QPushButton("↹ Pausen kürzen")
        self.chk_compress_gaps.setCheckable(True)
        self.chk_compress_gaps.setChecked(bool(self.config.ping_history_compress_gaps))
        self.chk_compress_gaps.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_compress_gaps.setStyleSheet(
            "QPushButton { background-color: #1A222D; border: 1px solid #334155; color: #64748B; "
            "border-radius: 10px; padding: 3px 8px; min-width: 0px; font-size: 8pt; font-weight: 600; }"
            "QPushButton:checked { background-color: rgba(56, 189, 248, 0.16); "
            "border: 1px solid #38BDF8; color: #BAE6FD; }"
        )
        self.chk_compress_gaps.setToolTip(
            "Komprimiert längere Messpausen (z. B. Ruhezustand oder ausgefilterte Netze) auf schmale Trennmarken, damit aktive Phasen mehr Platz im Diagramm erhalten."
        )
        self.chk_compress_gaps.toggled.connect(self._on_compress_gaps_toggled)

        self.btn_export_csv = QPushButton("CSV")
        self.btn_export_csv.setToolTip("Aktuelle Verlaufsdaten als CSV exportieren.")
        self.btn_export_csv.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_csv.setStyleSheet("QPushButton { padding: 3px 8px; min-width: 0px; font-size: 8pt; }")
        self.btn_export_csv.clicked.connect(self._on_export_csv)

        overlay_row.addWidget(self.chk_show_lan)
        overlay_row.addWidget(self.chk_show_dns)
        overlay_row.addWidget(self.chk_idle_only)
        overlay_row.addStretch(1)
        overlay_row.addWidget(self.chk_compress_gaps)
        overlay_row.addWidget(self.btn_export_csv)
        chart_lay.addLayout(overlay_row)

        # Main Dual Chart
        self.graph_widget = PingHistoryGraphWidget(self.config, self)
        chart_lay.addWidget(self.graph_widget)

        # Hourly Profile Header + Widget
        lbl_profile = QLabel("Tageszeit-Profil (00–23 Uhr, lokaler Median-Ping)")
        lbl_profile.setWordWrap(True)
        lbl_profile.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Maximum)
        lbl_profile.setStyleSheet("color: #94A3B8; font-size: 8.2pt; font-weight: bold;")
        chart_lay.addWidget(lbl_profile)

        self.hourly_widget = HourlyProfileWidget(self.config, self)
        chart_lay.addWidget(self.hourly_widget)
        chart_lay.addStretch(1)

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

        # --- Subview 2: Analyse (Qualitäts-Score, Insights & Netz-Vergleich) ---
        self.insights_widget = PingHistoryInsightsWidget(self)
        self.view_stack.addWidget(self.insights_widget)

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
        frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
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
        if 0 <= idx < self.view_stack.count():
            self.view_stack.setCurrentIndex(idx)
        else:
            self.view_stack.setCurrentIndex(0)
        self.refresh_data()

    def _on_range_clicked(self, idx: int) -> None:
        if 0 <= idx < len(self._RANGE_OPTIONS):
            self._selected_hours = self._RANGE_OPTIONS[idx][1]
            self.refresh_data()

    def _on_compress_gaps_toggled(self, checked: bool) -> None:
        self.config.ping_history_compress_gaps = bool(checked)
        self.config.save()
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
        if self.cmb_endpoint.isHidden():
            return None
        ep = self.cmb_endpoint.currentData()
        return str(ep) if ep else None

    def _selected_network_mode(self) -> str | None:
        if self.cmb_network_mode.isHidden():
            return None
        mode = self.cmb_network_mode.currentData()
        return str(mode) if mode else None

    def _sync_network_mode_combo(self) -> None:
        if self.store is None or not self.store.db_exists():
            self.cmb_network_mode.setVisible(False)
            return
        modes = self.store.list_network_modes()
        if len(modes) <= 1:
            self.cmb_network_mode.setVisible(False)
            return

        current = self.cmb_network_mode.currentData()
        self.cmb_network_mode.blockSignals(True)
        self.cmb_network_mode.clear()
        self.cmb_network_mode.addItem("Alle Netze", "")
        for mode in modes:
            self.cmb_network_mode.addItem(format_network_mode(mode), mode)
        if current:
            idx = self.cmb_network_mode.findData(current)
            if idx >= 0:
                self.cmb_network_mode.setCurrentIndex(idx)
        self.cmb_network_mode.blockSignals(False)
        self.cmb_network_mode.setVisible(True)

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
        self._sync_network_mode_combo()

        idle_only = self.chk_idle_only.isChecked()
        endpoint = self._selected_endpoint()
        network_mode = self._selected_network_mode()
        buckets, summary = self.store.query_range(
            self._selected_hours,
            endpoint=endpoint,
            network_mode=network_mode,
            idle_only=idle_only,
        )
        hourly = self.store.query_hourly_profile(
            self._selected_hours,
            endpoint=endpoint,
            network_mode=network_mode,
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

        # Refresh Chronicle subview
        events, ev_summary = self.store.query_health_events(
            self._selected_hours,
            severe_only=self.chk_severe_only.isChecked(),
            network_mode=network_mode,
        )
        self._ev_uptime_val.setText(f"{ev_summary.uptime_pct:.2f} %".replace(".", ","))
        self._ev_uptime_sub.setText(f"{ev_summary.outage_events} Ausfälle")
        self._ev_count_val.setText(str(ev_summary.total_events))
        self._ev_count_sub.setText("im Zeitraum")
        self._ev_down_val.setText(_fmt_duration(ev_summary.total_downtime_sec))
        self._ev_down_sub.setText("gesamt")
        self._render_events_list(events)

        # Refresh Analysis subview & graph baseline/anomaly overlays
        if network_mode is None:
            all_mode_buckets = buckets
        else:
            all_mode_buckets, _ = self.store.query_range(
                self._selected_hours,
                endpoint=endpoint,
                network_mode=None,
                idle_only=idle_only,
            )
        report = compute_ping_insights(
            buckets,
            summary,
            hourly,
            ev_summary,
            all_mode_buckets=all_mode_buckets,
        )
        normal_band = (
            (report.baseline.p10_ms, report.baseline.p90_ms)
            if report.has_enough_data
            and report.baseline.p10_ms is not None
            and report.baseline.p90_ms is not None
            else None
        )
        self.graph_widget.set_data(
            buckets,
            summary.median_ping_ms,
            self._selected_hours,
            show_lan=self.chk_show_lan.isChecked(),
            show_dns=self.chk_show_dns.isChecked(),
            compress_gaps=self.chk_compress_gaps.isChecked(),
            normal_band=normal_band,
            anomaly_timestamps=report.anomaly_timestamps if report.has_enough_data else frozenset(),
            baseline_median_ms=report.baseline.median_ms if report.has_enough_data else None,
        )
        self.hourly_widget.set_entries(hourly)
        self.insights_widget.set_report(report)

        size_str = _fmt_size(self.store.db_size_bytes())
        ret = self.config.ping_history_retention_days
        ret_str = "Unbegrenzt" if ret == 0 else f"{ret} Tage"
        self.lbl_footer_meta.setText(
            f"Datenbank: {self.store.db_path} ({size_str}) • Aufbewahrung: {ret_str} • Detail-Buckets: 30 Tage (1 Min), danach 1 Std"
        )
        self.view_stack.updateGeometry()
        self.stack.updateGeometry()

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

            mode_suffix = (
                f"  •  {format_network_mode(ev.network_mode)}"
                if ev.network_mode and ev.network_mode != NETWORK_MODE_UNKNOWN
                else ""
            )
            lbl_head = QLabel(f"{tag}  •  {start_str} – {end_str} ({dur_str}){mode_suffix}")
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
        self.view_stack.updateGeometry()
        self.stack.updateGeometry()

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
            network_mode=self._selected_network_mode(),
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
            network_mode=self._selected_network_mode(),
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
