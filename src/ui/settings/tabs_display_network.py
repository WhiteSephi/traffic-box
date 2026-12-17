"""Display (layout & themes) and Network (PC-traffic, health, ping history) tab builders."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from src.config import get_config_dir
from src.ui.color_picker import ColorButton, THEMES


class SettingsDisplayNetworkMixin:
    """Mixin providing the 'Anzeige' and 'Netzwerk' tabs for SettingsDialog."""

    def _build_display_tab(self) -> QWidget:
        """Build the 'Anzeige' tab with segmented subpages (Layout & Themes)."""
        tab_display = QWidget()
        disp_layout = QVBoxLayout(tab_display)
        disp_layout.setContentsMargins(8, 8, 8, 8)
        disp_layout.setSpacing(8)

        # Globale Darstellung (Skalierung & Deckkraft)
        ui_scale_group = QGroupBox("Globale Darstellung")
        ui_scale_form = QFormLayout(ui_scale_group)
        ui_scale_form.setContentsMargins(10, 10, 10, 10)
        ui_scale_form.setVerticalSpacing(6)

        scale_row = QHBoxLayout()
        # Slider works in discrete 5% steps (14..60 -> 70%..300%)
        self.slider_ui_scale = QSlider(Qt.Orientation.Horizontal)
        self.slider_ui_scale.setRange(14, 60)
        self.slider_ui_scale.setSingleStep(1)
        self.slider_ui_scale.setPageStep(5)
        self.slider_ui_scale.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.slider_ui_scale.setTickInterval(5)
        self.slider_ui_scale.setToolTip(
            "Globale Schrift- und Widget-Größe in Prozent (70–300 % in 5 %-Schritten)."
        )

        self.spin_ui_scale = QSpinBox()
        self.spin_ui_scale.setRange(70, 300)
        self.spin_ui_scale.setSingleStep(5)
        self.spin_ui_scale.setSuffix("%")
        self.spin_ui_scale.setToolTip(
            "Globale Schrift- und Widget-Größe in Prozent (70–300 % in 5 %-Schritten)."
        )

        self.slider_ui_scale.valueChanged.connect(
            lambda val: self.spin_ui_scale.setValue(val * 5)
        )
        self.spin_ui_scale.valueChanged.connect(
            lambda val: self.slider_ui_scale.setValue(max(14, min(60, int(round(val / 5.0)))))
        )

        btn_scale_100 = QPushButton("100% (Standard)")
        btn_scale_100.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_scale_100.setToolTip("Setzt die globale UI-Skalierung auf 100 % zurück.")
        btn_scale_100.clicked.connect(lambda: self.spin_ui_scale.setValue(100))

        scale_row.addWidget(self.slider_ui_scale, 1)
        scale_row.addWidget(self.spin_ui_scale, 0)
        scale_row.addWidget(btn_scale_100, 0)

        ui_scale_form.addRow("UI-Skalierung:", scale_row)

        opacity_row = QHBoxLayout()
        self.slider_opacity = QSlider(Qt.Orientation.Horizontal)
        self.slider_opacity.setRange(25, 100)
        self.slider_opacity.setToolTip("Hintergrund-Transparenz des Widgets (25–100 %).")
        self.lbl_opacity_val = QLabel("85%")
        self.slider_opacity.valueChanged.connect(
            lambda v: self.lbl_opacity_val.setText(f"{v}%")
        )
        opacity_row.addWidget(self.slider_opacity, 1)
        opacity_row.addWidget(self.lbl_opacity_val)
        ui_scale_form.addRow("Deckkraft:", opacity_row)

        lbl_scale_hint = QLabel(
            "Skaliert Schrift, Buttons, Status-Anzeigen und Zähler für hochauflösende Bildschirme."
        )
        lbl_scale_hint.setStyleSheet("color: #8E9297; font-size: 8.5pt;")
        lbl_scale_hint.setWordWrap(True)
        ui_scale_form.addRow(lbl_scale_hint)
        disp_layout.addWidget(ui_scale_group)

        # Skalierung & Leitungskapazität
        scale_group = QGroupBox("Graph-Skalierung && Leitungskapazität")
        scale_form = QFormLayout(scale_group)
        scale_form.setContentsMargins(10, 10, 10, 10)
        scale_form.setVerticalSpacing(6)

        self.cmb_scale_mode = QComboBox()
        self.cmb_scale_mode.addItem("Wurzel-Skala (Smart)", "sqrt")
        self.cmb_scale_mode.addItem("Dynamisch (Auto-Peak)", "dynamic")
        self.cmb_scale_mode.addItem("Fix auf Leitungskapazität", "fixed")
        self.cmb_scale_mode.setToolTip(
            "Wurzel-Skala: macht kleine und große Raten gleichzeitig sichtbar.\n"
            "Dynamisch: skaliert auf den aktuellen Peak im Zeitfenster.\n"
            "Fix: 100 % Graphhöhe entspricht der Leitungskapazität."
        )

        self.chk_auto_link = QCheckBox("Leitungskapazität automatisch per UPnP lesen")
        self.chk_auto_link.setToolTip(
            "Liest die maximale Down-/Upload-Bandbreite direkt von der FRITZ!Box aus (bei Lokal-Fallback wird dynamisch skaliert)."
        )
        self.chk_auto_link.toggled.connect(self._on_auto_link_toggled)

        self.spin_max_down = QDoubleSpinBox()
        self.spin_max_down.setRange(1.0, 10000.0)
        self.spin_max_down.setDecimals(1)
        self.spin_max_down.setSuffix(" Mbit/s")
        self.spin_max_down.setToolTip(
            "Manuelle Download-Kapazität für Auslastungsbalken und Fix-Skalierung (bei Auto-Erkennung deaktiviert)."
        )

        self.spin_max_up = QDoubleSpinBox()
        self.spin_max_up.setRange(0.5, 10000.0)
        self.spin_max_up.setDecimals(1)
        self.spin_max_up.setSuffix(" Mbit/s")
        self.spin_max_up.setToolTip(
            "Manuelle Upload-Kapazität für Auslastungsbalken und Fix-Skalierung (bei Auto-Erkennung deaktiviert)."
        )

        self.spin_history_sec = QSpinBox()
        self.spin_history_sec.setRange(10, 600)
        self.spin_history_sec.setSingleStep(10)
        self.spin_history_sec.setSuffix(" Sek.")
        self.spin_history_sec.setToolTip(
            "Sichtbares Zeitfenster des Live-Graphen und der Peak-Berechnung (Standard: 60 Sekunden)."
        )

        scale_form.addRow("Skalierungs-Modus:", self.cmb_scale_mode)
        scale_form.addRow("Graph-Zeitfenster:", self.spin_history_sec)
        scale_form.addRow(self.chk_auto_link)
        scale_form.addRow("Max. Download (Manuell):", self.spin_max_down)
        scale_form.addRow("Max. Upload (Manuell):", self.spin_max_up)
        disp_layout.addWidget(scale_group)

        # Raten & Graphen-Darstellung
        rates_group = QGroupBox("Raten- && Graphen-Darstellung")
        rates_grid = QGridLayout(rates_group)
        rates_grid.setContentsMargins(10, 10, 10, 10)
        rates_grid.setVerticalSpacing(6)

        self.chk_compact = QCheckBox("Kompakt-Modus")
        self.chk_compact.setToolTip("Blendet den Graphen aus und zeigt nur Live-Raten und Status-Anzeigen.")
        self.chk_graph_only = QCheckBox("Nur-Graph-Modus")
        self.chk_graph_only.setToolTip("Blendet die oberen Raten-Zahlen aus und maximiert die Fläche für den Live-Graph.")
        self.chk_switch_up_down = QCheckBox("Download oben / Upload unten")
        self.chk_switch_up_down.setToolTip("Legt die Reihenfolge der beiden Traffic-Graphen fest (aus = Upload oben).")
        self.chk_show_bits = QCheckBox("Als Bit/s anzeigen")
        self.chk_show_bits.setToolTip("Zeigt Geschwindigkeiten in kbit/s bzw. Mbit/s statt in kB/s bzw. MB/s an.")
        self.chk_show_peak = QCheckBox("Peak-Rate anzeigen")
        self.chk_show_peak.setToolTip("Zeigt unter den Live-Raten zusätzlich den höchsten Wert im sichtbaren Zeitfenster an.")
        self.chk_show_guest_meta = QCheckBox("Gäste-WLAN-Rate anzeigen")
        self.chk_show_guest_meta.setToolTip(
            "Zeigt den aktuellen Gäste-WLAN-Anteil direkt unter den Haupt-Raten an (benötigt Fritz!OS Login)."
        )
        self.chk_session_totals = QCheckBox("Footer-Zähler:")
        self.chk_session_totals.setToolTip("Blendet den ausgewählten Datenvolumen-Zähler unten im Footer ein.")

        self.chk_compact.toggled.connect(
            lambda chk: self.chk_graph_only.setChecked(False) if chk else None
        )
        self.chk_graph_only.toggled.connect(
            lambda chk: self.chk_compact.setChecked(False) if chk else None
        )

        self.cmb_footer_mode = QComboBox()
        self.cmb_footer_mode.setToolTip(
            "Zeitraum für den Volumen-Zähler im Footer („Seit Widget-Start“ funktioniert auch ohne Fritz!OS Login)."
        )
        self.cmb_footer_mode.addItem("Heute (Fritz!Box Online-Zähler)", "today")
        self.cmb_footer_mode.addItem("Gestern (Fritz!Box Online-Zähler)", "yesterday")
        self.cmb_footer_mode.addItem("Aktuelle Woche (Fritz!Box Online-Zähler)", "week")
        self.cmb_footer_mode.addItem("Aktueller Monat (Fritz!Box Online-Zähler)", "month")
        self.cmb_footer_mode.addItem("Vormonat (Fritz!Box Online-Zähler)", "last_month")
        self.cmb_footer_mode.addItem("Seit Widget-Start (ohne Login)", "session")

        rates_grid.addWidget(self.chk_compact, 0, 0)
        rates_grid.addWidget(self.chk_graph_only, 0, 1)
        rates_grid.addWidget(self.chk_switch_up_down, 1, 0)
        rates_grid.addWidget(self.chk_show_bits, 1, 1)
        rates_grid.addWidget(self.chk_show_peak, 2, 0)
        rates_grid.addWidget(self.chk_show_guest_meta, 2, 1)

        footer_row = QHBoxLayout()
        footer_row.addWidget(self.chk_session_totals)
        footer_row.addWidget(self.cmb_footer_mode, 1)
        rates_grid.addLayout(footer_row, 3, 0, 1, 2)
        disp_layout.addWidget(rates_group)
        disp_layout.addStretch(1)

        # Subpage 2: Themes & Farben
        tab_colors = self._build_colors_subpage()

        # Container für Tab 3 ("Anzeige") mit Segment-Bar analog SystemBox
        tab_display_container = QWidget()
        disp_container_layout = QVBoxLayout(tab_display_container)
        disp_container_layout.setContentsMargins(0, 8, 0, 0)
        disp_container_layout.setSpacing(4)

        seg_row = QHBoxLayout()
        seg_row.setContentsMargins(9, 0, 9, 0)

        seg_bar = QFrame()
        seg_bar.setObjectName("displaySegmentBar")
        seg_layout = QHBoxLayout(seg_bar)
        seg_layout.setContentsMargins(3, 3, 3, 3)
        seg_layout.setSpacing(3)

        self.btn_sub_display = QPushButton("Darstellung && Layout")
        self.btn_sub_display.setCheckable(True)
        self.btn_sub_display.setChecked(True)
        self.btn_sub_display.setMinimumWidth(165)
        self.btn_sub_display.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_sub_theme = QPushButton("Themes && Farben")
        self.btn_sub_theme.setCheckable(True)
        self.btn_sub_theme.setMinimumWidth(165)
        self.btn_sub_theme.setCursor(Qt.CursorShape.PointingHandCursor)

        self._display_seg_group = QButtonGroup(self)
        self._display_seg_group.setExclusive(True)
        self._display_seg_group.addButton(self.btn_sub_display, 0)
        self._display_seg_group.addButton(self.btn_sub_theme, 1)
        self._display_seg_group.idClicked.connect(self._set_display_subpage)

        seg_layout.addWidget(self.btn_sub_display)
        seg_layout.addWidget(self.btn_sub_theme)
        self._style_display_segment_bar(seg_bar)

        seg_row.addWidget(seg_bar)
        seg_row.addStretch(1)
        disp_container_layout.addLayout(seg_row)

        self.display_stack = QStackedWidget()
        self.display_stack.addWidget(self._wrap_in_scroll(tab_display))
        self.display_stack.addWidget(self._wrap_in_scroll(tab_colors))
        disp_container_layout.addWidget(self.display_stack, 1)

        return tab_display_container

    def _build_colors_subpage(self) -> QWidget:
        """Build the 'Themes & Farben' subpage inside the Display tab."""
        tab_colors = QWidget()
        col_layout = QVBoxLayout(tab_colors)
        col_layout.setContentsMargins(8, 8, 8, 8)
        col_layout.setSpacing(8)

        # Theme Schnellauswahl
        theme_group = QGroupBox("Theme-Schnellauswahl")
        theme_layout = QHBoxLayout(theme_group)
        theme_layout.setContentsMargins(10, 8, 10, 8)
        self.cmb_theme = QComboBox()
        self.cmb_theme.addItems(list(THEMES.keys()) + ["Benutzerdefiniert"])
        self.cmb_theme.setToolTip(
            "Wählt eine Farbvorlage direkt in die Farbfelder darunter. "
            "Speichern über „Übernehmen“ oder „OK“."
        )
        self.cmb_theme.activated.connect(self._apply_selected_theme)

        theme_layout.addWidget(QLabel("Vorlage:"))
        theme_layout.addWidget(self.cmb_theme, 1)
        col_layout.addWidget(theme_group)

        colors_row = QHBoxLayout()
        colors_row.setSpacing(10)

        # Traffic & Ping Graphen
        traffic_group = QGroupBox("Graphen && Signale")
        traffic_form = QFormLayout(traffic_group)
        traffic_form.setContentsMargins(10, 10, 10, 10)
        traffic_form.setVerticalSpacing(6)
        self.btn_col_down = ColorButton(self.config.download_color)
        self.btn_col_up = ColorButton(self.config.upload_color)
        self.btn_col_guest_down = ColorButton(self.config.guest_download_color)
        self.btn_col_guest_up = ColorButton(self.config.guest_upload_color)
        self.btn_col_ping = ColorButton(self.config.ping_color)
        self.btn_col_jitter = ColorButton(self.config.jitter_color)

        traffic_form.addRow("Download-Farbe:", self.btn_col_down)
        traffic_form.addRow("Upload-Farbe:", self.btn_col_up)
        traffic_form.addRow("Gäste-Download:", self.btn_col_guest_down)
        traffic_form.addRow("Gäste-Upload:", self.btn_col_guest_up)
        traffic_form.addRow("Ping-Farbe:", self.btn_col_ping)
        traffic_form.addRow("Jitter-Farbe:", self.btn_col_jitter)
        colors_row.addWidget(traffic_group)

        # Widget Design & Hintergrund
        theme_box = QGroupBox("Widget Design")
        theme_form = QFormLayout(theme_box)
        theme_form.setContentsMargins(10, 10, 10, 10)
        theme_form.setVerticalSpacing(6)
        self.btn_col_bg = ColorButton(self.config.background_color)
        self.btn_col_border = ColorButton(self.config.border_color)
        self.btn_col_grid = ColorButton(self.config.grid_color)
        self.btn_col_title = ColorButton(self.config.title_color)

        theme_form.addRow("Hintergrund:", self.btn_col_bg)
        theme_form.addRow("Rahmen:", self.btn_col_border)
        theme_form.addRow("Raster (Grid):", self.btn_col_grid)
        theme_form.addRow("Titelfarbe:", self.btn_col_title)
        colors_row.addWidget(theme_box)

        for btn_col in (
            self.btn_col_down,
            self.btn_col_up,
            self.btn_col_guest_down,
            self.btn_col_guest_up,
            self.btn_col_ping,
            self.btn_col_jitter,
            self.btn_col_bg,
            self.btn_col_border,
            self.btn_col_grid,
            self.btn_col_title,
        ):
            btn_col.color_changed.connect(self._sync_theme_dropdown_from_buttons)

        col_layout.addLayout(colors_row)
        col_layout.addStretch(1)
        return tab_colors

    def _build_network_tab(self) -> QWidget:
        """Build the 'Netzwerk' tab with segmented subpages (Diagnostics & Ping History)."""
        tab_net_diag = QWidget()
        net_layout = QVBoxLayout(tab_net_diag)
        net_layout.setContentsMargins(8, 8, 8, 8)
        net_layout.setSpacing(8)

        # Local Device Group
        pc_group = QGroupBox("Lokales Gerät (Eigener PC-Traffic Anteil)")
        pc_layout = QVBoxLayout(pc_group)
        pc_layout.setContentsMargins(10, 10, 10, 10)
        self.chk_local_pc = QCheckBox("Eigenen PC-Traffic überwachen")
        self.chk_local_pc.setToolTip(
            "Ermittelt den Anteil dieses PCs am gesamten Router-Traffic (Windows iphlpapi / Linux /proc/net/dev)."
        )
        self.chk_pc_in_graph = QCheckBox("Anteil im Graphen einfärben")
        self.chk_pc_in_graph.setToolTip(
            "Zeichnet den Traffic dieses PCs als abgedunkelte Fläche innerhalb des Gesamt-Graphen ein."
        )
        self.chk_pc_in_header = QCheckBox("Eigene Rate im Header anzeigen")
        self.chk_pc_in_header.setToolTip(
            "Zeigt die aktuelle Rate dieses PCs als zusätzliche Textzeile unter den Haupt-Raten an."
        )
        self.chk_local_pc.toggled.connect(self._on_local_pc_toggled)

        pc_layout.addWidget(self.chk_local_pc)
        pc_sub_layout = QVBoxLayout()
        pc_sub_layout.setContentsMargins(20, 2, 0, 0)
        pc_sub_layout.setSpacing(5)
        pc_sub_layout.addWidget(self.chk_pc_in_graph)
        pc_sub_layout.addWidget(self.chk_pc_in_header)
        pc_layout.addLayout(pc_sub_layout)
        net_layout.addWidget(pc_group)

        # Internet-Diagnose & Erreichbarkeit
        diag_group = QGroupBox("Internet-Erreichbarkeit && DNS")
        diag_form = QFormLayout(diag_group)
        diag_form.setContentsMargins(10, 10, 10, 10)
        diag_form.setVerticalSpacing(6)

        self.chk_wan_pill = QCheckBox("Internet-Status im Footer anzeigen")
        self.chk_wan_pill.setToolTip(
            "Zeigt den Verbindungsstatus links im Footer an (Klick öffnet Diagnose-Details)."
        )
        self.chk_dns_pill = QCheckBox("System-DNS überwachen")
        self.chk_dns_pill.setToolTip(
            "Misst die Antwortzeit des aktiven System-DNS und zeigt sie rechts im Footer an."
        )

        self.chk_internet_health = QCheckBox("Aktive Internet-Erreichbarkeit prüfen")
        self.chk_internet_health.setToolTip(
            "Prüft HTTPS-Verbindung, Router-Ping und Latenz-Normalwert — erkennt Ausfälle und DNS-Störungen."
        )
        self.chk_internet_health.toggled.connect(self._on_internet_health_toggled)

        self.cmb_health_ip_mode = QComboBox()
        self.cmb_health_ip_mode.addItem("Automatisch (IPv4 + IPv6 falls verfügbar)", "auto")
        self.cmb_health_ip_mode.addItem("Nur IPv4 prüfen", "ipv4_only")
        self.cmb_health_ip_mode.addItem("Dual-Stack erzwingen (IPv4 & IPv6)", "dual_stack")
        self.cmb_health_ip_mode.setToolTip(
            "Automatisch: prüft IPv4 und zusätzlich IPv6, falls verfügbar.\n"
            "Nur IPv4 / Dual-Stack: erzwingt die jeweilige Prüfung."
        )

        self.spin_health_interval = QSpinBox()
        self.spin_health_interval.setRange(10, 120)
        self.spin_health_interval.setSuffix(" Sek.")
        self.spin_health_interval.setToolTip(
            "Prüfintervall im Normalbetrieb (schaltet bei Störungen auf 5-Sekunden-Schnellprüfung um)."
        )

        self.chk_health_uncached_dns = QCheckBox("Direkte DNS-Prüfung (ohne Cache)")
        self.chk_health_uncached_dns.setToolTip(
            "Umgeht lokale DNS-Caches per Zufalls-Subdomain und reduziert DNS-Anfragen im Normalbetrieb."
        )

        diag_form.addRow("", self.chk_wan_pill)
        diag_form.addRow("", self.chk_dns_pill)
        diag_form.addRow("", self.chk_internet_health)
        diag_form.addRow("IP-Protokollmodus:", self.cmb_health_ip_mode)
        diag_form.addRow("Prüfintervall (Normal):", self.spin_health_interval)
        diag_form.addRow("", self.chk_health_uncached_dns)
        net_layout.addWidget(diag_group)
        net_layout.addStretch(1)

        # Subpage 2: Ping & Langzeitstatistik
        tab_net_ping = QWidget()
        ping_layout = QVBoxLayout(tab_net_ping)
        ping_layout.setContentsMargins(8, 8, 8, 8)
        ping_layout.setSpacing(8)

        ping_live_group = QGroupBox("Live-Ping && Jitter")
        ping_live_form = QFormLayout(ping_live_group)
        ping_live_form.setContentsMargins(10, 10, 10, 10)
        ping_live_form.setVerticalSpacing(6)

        self.chk_ping_graph = QCheckBox("Ping- && Jitter-Graph anzeigen")
        self.chk_ping_graph.setToolTip(
            "Zeichnet unterhalb der Traffic-Graphen eine Echtzeit-Kurve für Latenz, Jitter und Paketverlust."
        )
        self.cmb_ping_endpoint = QComboBox()
        self.cmb_ping_endpoint.setEditable(True)
        self.cmb_ping_endpoint.addItems(["1.1.1.1", "8.8.8.8", "9.9.9.9", "heise.de", "google.com"])
        self.cmb_ping_endpoint.setToolTip(
            "Ziel-IP oder Hostname für die sekündliche ICMP-/TCP-Latenzmessung (Standard: 1.1.1.1)."
        )
        ping_live_form.addRow("", self.chk_ping_graph)
        ping_live_form.addRow("Ping-Ziel (Endpoint):", self.cmb_ping_endpoint)
        ping_layout.addWidget(ping_live_group)

        history_group = QGroupBox("Langzeitstatistik (SQLite-Archiv)")
        history_form = QFormLayout(history_group)
        history_form.setContentsMargins(10, 10, 10, 10)
        history_form.setVerticalSpacing(6)

        self.chk_ping_history = QCheckBox("Langzeitmessung aktivieren")
        self.chk_ping_history.setToolTip(
            "Speichert Ping, Jitter, LAN-Ping, DNS-Latenz und Störungs-Chronik lokal in ping_history.db (wird erst bei Aktivierung angelegt)."
        )
        self.chk_ping_history.toggled.connect(lambda _chk: self._update_ping_history_meta())

        self.cmb_ping_history_retention = QComboBox()
        self.cmb_ping_history_retention.addItem("90 Tage", 90)
        self.cmb_ping_history_retention.addItem("1 Jahr (365 Tage)", 365)
        self.cmb_ping_history_retention.addItem("2 Jahre (730 Tage)", 730)
        self.cmb_ping_history_retention.addItem("Unbegrenzt", 0)
        self.cmb_ping_history_retention.setToolTip(
            "Steuert nur das 1-Stunden-Langzeitarchiv ab Tag 31. Die letzten 30 Tage bleiben immer im 1-Minuten-Detail."
        )

        self.lbl_ping_history_info = QLabel("")
        self.lbl_ping_history_info.setWordWrap(True)
        self.lbl_ping_history_info.setStyleSheet("color: #8E9297; font-size: 8.3pt;")

        hist_btn_row = QHBoxLayout()
        hist_btn_row.setSpacing(6)
        self.btn_open_ping_history = QPushButton("📊 Langzeitstatistik öffnen…")
        self.btn_open_ping_history.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_ping_history.clicked.connect(self._on_open_ping_history_clicked)
        self.btn_delete_ping_history = QPushButton("Daten löschen…")
        self.btn_delete_ping_history.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_delete_ping_history.clicked.connect(self._on_delete_ping_history_clicked)
        hist_btn_row.addWidget(self.btn_open_ping_history)
        hist_btn_row.addWidget(self.btn_delete_ping_history)
        hist_btn_row.addStretch(1)

        history_form.addRow("", self.chk_ping_history)
        history_form.addRow("Aufbewahrungsdauer:", self.cmb_ping_history_retention)
        history_form.addRow(self.lbl_ping_history_info)
        history_form.addRow(hist_btn_row)
        ping_layout.addWidget(history_group)
        ping_layout.addStretch(1)

        # Container für Tab 4 ("Netzwerk") mit Segment-Bar
        tab_net_container = QWidget()
        net_container_layout = QVBoxLayout(tab_net_container)
        net_container_layout.setContentsMargins(0, 8, 0, 0)
        net_container_layout.setSpacing(4)

        net_seg_row = QHBoxLayout()
        net_seg_row.setContentsMargins(9, 0, 9, 0)

        net_seg_bar = QFrame()
        net_seg_bar.setObjectName("displaySegmentBar")
        net_seg_layout = QHBoxLayout(net_seg_bar)
        net_seg_layout.setContentsMargins(3, 3, 3, 3)
        net_seg_layout.setSpacing(3)

        self.btn_sub_net_diag = QPushButton("PC-Traffic && Diagnose")
        self.btn_sub_net_diag.setCheckable(True)
        self.btn_sub_net_diag.setChecked(True)
        self.btn_sub_net_diag.setMinimumWidth(165)
        self.btn_sub_net_diag.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_sub_net_ping = QPushButton("Ping && Langzeitstatistik")
        self.btn_sub_net_ping.setCheckable(True)
        self.btn_sub_net_ping.setMinimumWidth(165)
        self.btn_sub_net_ping.setCursor(Qt.CursorShape.PointingHandCursor)

        self._net_seg_group = QButtonGroup(self)
        self._net_seg_group.setExclusive(True)
        self._net_seg_group.addButton(self.btn_sub_net_diag, 0)
        self._net_seg_group.addButton(self.btn_sub_net_ping, 1)
        self._net_seg_group.idClicked.connect(self._set_network_subpage)

        net_seg_layout.addWidget(self.btn_sub_net_diag)
        net_seg_layout.addWidget(self.btn_sub_net_ping)
        self._style_display_segment_bar(net_seg_bar)

        net_seg_row.addWidget(net_seg_bar)
        net_seg_row.addStretch(1)
        net_container_layout.addLayout(net_seg_row)

        self.network_stack = QStackedWidget()
        self.network_stack.addWidget(self._wrap_in_scroll(tab_net_diag))
        self.network_stack.addWidget(self._wrap_in_scroll(tab_net_ping))
        net_container_layout.addWidget(self.network_stack, 1)

        return tab_net_container

    def _style_display_segment_bar(self, bar: QFrame) -> None:
        """Apply palette-aware high-contrast QSS to the segmented subpage bar (aligned with SystemBox)."""
        is_dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        if is_dark:
            track_bg = "rgba(255, 255, 255, 12)"
            track_border = "rgba(255, 255, 255, 38)"
            btn_fg = "rgba(255, 255, 255, 195)"
            hover_bg = "rgba(255, 255, 255, 20)"
            checked_bg = "palette(button)"
            checked_fg = "palette(button-text)"
        else:
            track_bg = "rgba(0, 0, 0, 12)"
            track_border = "rgba(0, 0, 0, 35)"
            btn_fg = "rgba(0, 0, 0, 195)"
            hover_bg = "rgba(0, 0, 0, 18)"
            checked_bg = "palette(base)"
            checked_fg = "palette(window-text)"

        bar.setStyleSheet(
            f"""
            QFrame#displaySegmentBar {{
                background-color: {track_bg};
                border: 1px solid {track_border};
                border-radius: 7px;
            }}
            QFrame#displaySegmentBar QPushButton {{
                background: transparent;
                color: {btn_fg};
                border: 1px solid transparent;
                border-radius: 5px;
                padding: 5px 14px;
            }}
            QFrame#displaySegmentBar QPushButton:hover:!checked {{
                background-color: {hover_bg};
                color: palette(window-text);
            }}
            QFrame#displaySegmentBar QPushButton:checked {{
                background-color: {checked_bg};
                color: {checked_fg};
                border: 1px solid palette(highlight);
                font-weight: 600;
            }}
            """
        )

    def _set_display_subpage(self, index: int) -> None:
        """Switch subpage inside the Display tab and sync segmented toggle state."""
        if index not in (0, 1):
            return
        self.display_stack.setCurrentIndex(index)
        if index == 0:
            self.btn_sub_display.setChecked(True)
        else:
            self.btn_sub_theme.setChecked(True)

    def _apply_selected_theme(self) -> None:
        """Apply a selected color theme preset across all color buttons."""
        theme_name = self.cmb_theme.currentText()
        theme = THEMES.get(theme_name)
        if not theme:
            return
        self.btn_col_down.hex_color = theme["down"]
        self.btn_col_up.hex_color = theme["up"]
        self.btn_col_guest_down.hex_color = theme["guest_down"]
        self.btn_col_guest_up.hex_color = theme["guest_up"]
        self.btn_col_ping.hex_color = theme["ping"]
        self.btn_col_jitter.hex_color = theme["jitter"]
        self.btn_col_bg.hex_color = theme["bg"]
        self.btn_col_border.hex_color = theme["border"]
        self.btn_col_grid.hex_color = theme["grid"]
        self.btn_col_title.hex_color = theme["title"]

    def _sync_theme_dropdown_from_buttons(self) -> None:
        """Select matching theme preset in cmb_theme or 'Benutzerdefiniert'."""
        current = {
            "down": self.btn_col_down.hex_color,
            "up": self.btn_col_up.hex_color,
            "guest_down": self.btn_col_guest_down.hex_color,
            "guest_up": self.btn_col_guest_up.hex_color,
            "ping": self.btn_col_ping.hex_color,
            "jitter": self.btn_col_jitter.hex_color,
            "bg": self.btn_col_bg.hex_color,
            "border": self.btn_col_border.hex_color,
            "grid": self.btn_col_grid.hex_color,
            "title": self.btn_col_title.hex_color,
        }
        for name, preset in THEMES.items():
            if all(current[k].upper() == preset[k].upper() for k in current):
                self.cmb_theme.setCurrentText(name)
                return
        self.cmb_theme.setCurrentText("Benutzerdefiniert")

    def _on_local_pc_toggled(self, checked: bool) -> None:
        self.chk_pc_in_graph.setEnabled(checked)
        self.chk_pc_in_header.setEnabled(checked)

    def _on_internet_health_toggled(self, checked: bool) -> None:
        self.cmb_health_ip_mode.setEnabled(checked)
        self.spin_health_interval.setEnabled(checked)
        self.chk_health_uncached_dns.setEnabled(checked)

    def _set_network_subpage(self, idx: int) -> None:
        self.network_stack.setCurrentIndex(1 if idx == 1 else 0)

    def _update_ping_history_meta(self) -> None:
        enabled = self.chk_ping_history.isChecked()
        self.cmb_ping_history_retention.setEnabled(enabled)
        db_path = (
            self._ping_history.db_path
            if self._ping_history is not None
            else (get_config_dir() / "ping_history.db")
        )
        if self._ping_history is not None:
            has_db = self._ping_history.db_exists()
            size_bytes = self._ping_history.db_size_bytes()
        else:
            try:
                has_db = db_path.is_file()
            except OSError:
                has_db = False
            size_bytes = 0

        if has_db:
            size_str = f"{max(1, size_bytes // 1024)} KB" if size_bytes < 1024 * 1024 else f"{size_bytes / (1024 * 1024):.1f} MB".replace(".", ",")
            status_txt = f"Datei vorhanden ({size_str}): {db_path}"
        elif enabled:
            status_txt = f"Wird beim nächsten Tick angelegt: {db_path}"
        else:
            status_txt = f"Deaktiviert — Datei wird erst bei Aktivierung angelegt ({db_path})."

        self.lbl_ping_history_info.setText(
            f"{status_txt}\n"
            "Erfasst Ping, Jitter, LAN-Ping, DNS-Latenz & Störungs-Chronik (30 Tage 1-Min-Detail, danach 1-Std-Archiv)."
        )
        self.btn_open_ping_history.setEnabled(
            self._on_open_ping_history is not None and (enabled or has_db)
        )
        self.btn_delete_ping_history.setEnabled(has_db and self._ping_history is not None)

    def _on_open_ping_history_clicked(self) -> None:
        if self.chk_ping_history.isChecked() != self.config.enable_ping_history:
            self._apply_changes()
        if self._on_open_ping_history is not None:
            self._on_open_ping_history()

    def _on_delete_ping_history_clicked(self) -> None:
        if self._ping_history is None:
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
        self._ping_history.delete_database()
        self._update_ping_history_meta()
