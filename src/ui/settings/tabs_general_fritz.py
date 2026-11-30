"""General and FRITZ!Box settings tab builders and connection test handler."""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.api.fritz_monitor import FritzGuestMonitorClient
from src.api.upnp_client import FritzUpnpClient
from src.config import get_app_dir
from src.logger import get_log_dir


class SettingsGeneralFritzMixin:
    """Mixin providing the 'Allgemein' and 'FRITZ!Box' tabs for SettingsDialog."""

    def _build_general_tab(self) -> QWidget:
        """Build the 'Allgemein' tab (autostart, window behavior, diagnostics)."""
        tab_general = QWidget()
        gen_layout = QVBoxLayout(tab_general)
        gen_layout.setContentsMargins(8, 8, 8, 8)
        gen_layout.setSpacing(8)

        # Systemstart & Autostart
        sys_group = QGroupBox("Systemstart && Autostart")
        sys_form = QFormLayout(sys_group)
        sys_form.setContentsMargins(10, 10, 10, 10)
        sys_form.setVerticalSpacing(6)

        self.chk_autostart = QCheckBox("Mit dem Betriebssystem starten")
        self.chk_autostart.setToolTip(
            "Startet TrafficBox automatisch nach der Anmeldung (Windows-Registry bzw. Linux-XDG-Autostart)."
        )
        self.spin_delay = QSpinBox()
        self.spin_delay.setRange(0, 120)
        self.spin_delay.setSuffix(" Sek.")
        self.spin_delay.setToolTip(
            "Wartezeit nach dem Systemstart vor der ersten Router-Abfrage (hilfreich, falls WLAN/Netzwerk erst verbindet)."
        )

        sys_form.addRow(self.chk_autostart)
        sys_form.addRow("Startverzögerung:", self.spin_delay)
        gen_layout.addWidget(sys_group)

        # Fenster & Verhalten (analog SystemBox)
        win_group = QGroupBox("Fenster && Verhalten")
        win_form = QFormLayout(win_group)
        win_form.setContentsMargins(10, 10, 10, 10)
        win_form.setVerticalSpacing(6)

        self.chk_always_on_top = QCheckBox("Immer im Vordergrund")
        self.chk_always_on_top.setToolTip("Hält das Widget dauerhaft über normalen Anwendungsfenstern sichtbar.")
        self.chk_locked_pos = QCheckBox("Widget-Position sperren")
        self.chk_locked_pos.setToolTip(
            "Verhindert versehentliches Verschieben per Maus und blendet den Größen-Anfasser aus."
        )
        self.chk_snap_edges = QCheckBox("An Bildschirmrändern einrasten")
        self.chk_snap_edges.setToolTip(
            "Richtet das Widget beim Verschieben magnetisch an Bildschirmrändern aus."
        )

        win_form.addRow(self.chk_always_on_top)
        win_form.addRow(self.chk_locked_pos)
        win_form.addRow(self.chk_snap_edges)
        gen_layout.addWidget(win_group)

        # Diagnose & Ordner
        diag_group = QGroupBox("Diagnose && Ordner")
        diag_layout = QVBoxLayout(diag_group)
        diag_layout.setContentsMargins(10, 10, 10, 10)
        diag_layout.setSpacing(6)

        self.chk_debug_logging = QCheckBox("Erweitertes Debug-Logging aktivieren")
        self.chk_debug_logging.setToolTip(
            "Schreibt detaillierte Diagnose-Ereignisse in eine rotierende Log-Datei "
            "(max. 3 MB, ohne Passwörter, Benutzernamen oder private IP-Adressen)."
        )
        diag_layout.addWidget(self.chk_debug_logging)

        diag_btn_row = QHBoxLayout()
        diag_btn_row.setSpacing(8)
        self.btn_open_app_dir = QPushButton("📂 Programmordner")
        self.btn_open_app_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_app_dir.setToolTip(
            f"Öffnet das aktuelle Programmverzeichnis im Dateimanager ({get_app_dir()})."
        )
        self.btn_open_app_dir.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(get_app_dir())))
        )
        self.btn_open_logs = QPushButton("📂 Log-Ordner")
        self.btn_open_logs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_logs.setToolTip("Öffnet das Verzeichnis mit der lokalen Log-Datei.")
        self.btn_open_logs.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(get_log_dir())))
        )
        self.btn_copy_diag = QPushButton("📋 Diagnose-Bericht")
        self.btn_copy_diag.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_diag.setToolTip(
            "Kopiert anonymisierte System-Infos und die letzten Log-Zeilen in die Zwischenablage."
        )
        self.btn_copy_diag.clicked.connect(self._copy_diagnostics_to_clipboard)
        diag_btn_row.addWidget(self.btn_open_app_dir)
        diag_btn_row.addWidget(self.btn_open_logs)
        diag_btn_row.addWidget(self.btn_copy_diag)
        diag_btn_row.addStretch(1)
        diag_layout.addLayout(diag_btn_row)

        gen_layout.addWidget(diag_group)
        gen_layout.addStretch(1)
        return tab_general

    def _build_fritz_tab(self) -> QWidget:
        """Build the 'FRITZ!Box' tab (UPnP connection & Fritz!OS login)."""
        tab_fritz = QWidget()
        fritz_layout = QVBoxLayout(tab_fritz)
        fritz_layout.setContentsMargins(8, 8, 8, 8)
        fritz_layout.setSpacing(8)

        # Verbindungsparameter
        conn_group = QGroupBox("Verbindungsparameter (UPnP)")
        conn_form = QFormLayout(conn_group)
        conn_form.setContentsMargins(10, 10, 10, 10)
        conn_form.setVerticalSpacing(6)

        self.txt_host = QLineEdit()
        self.txt_host.setPlaceholderText("z. B. fritz.box oder 192.168.178.1")
        self.txt_host.setToolTip(
            "Hostname oder IP-Adresse der FRITZ!Box (z. B. fritz.box oder 192.168.178.1)."
        )
        self.spin_port = QSpinBox()
        self.spin_port.setRange(1, 65535)
        self.spin_port.setToolTip(
            "UPnP-SOAP-Port der FRITZ!Box für Live-Raten und Verbindungsstatus (Standard: 49000)."
        )
        self.spin_refresh = QSpinBox()
        self.spin_refresh.setRange(1, 60)
        self.spin_refresh.setSuffix(" Sek.")
        self.spin_refresh.setToolTip("Abfrageintervall für Live-Traffic und Ping (Standard: 1 Sekunde).")

        conn_form.addRow("Fritz!Box Name/IP:", self.txt_host)

        row_nums = QHBoxLayout()
        row_nums.addWidget(QLabel("UPnP Port:"))
        row_nums.addWidget(self.spin_port)
        row_nums.addSpacing(16)
        row_nums.addWidget(QLabel("Aktualisierung:"))
        row_nums.addWidget(self.spin_refresh)
        row_nums.addStretch(1)
        conn_form.addRow(row_nums)
        fritz_layout.addWidget(conn_group)

        # Fritz!OS Login
        login_group = QGroupBox("Fritz!OS Login (für Online-Zähler && Gäste-WLAN)")
        login_form = QFormLayout(login_group)
        login_form.setContentsMargins(10, 10, 10, 10)
        login_form.setVerticalSpacing(6)

        self.chk_guest = QCheckBox("Fritz!OS Login aktivieren")
        self.chk_guest.setToolTip(
            "Ermöglicht das Auslesen der Online-Zähler (Heute/Woche/Monat) und der Gäste-WLAN-Auslastung."
        )
        self.chk_guest.toggled.connect(self._on_guest_toggled)
        self.txt_user = QLineEdit()
        self.txt_user.setPlaceholderText("Optional (leer lassen für Standard-Benutzer)")
        self.txt_user.setToolTip(
            "Optionaler FRITZ!Box-Benutzername (leer lassen, wenn nur ein allgemeines Gerätepasswort genutzt wird)."
        )
        self.txt_pass = QLineEdit()
        self.txt_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_pass.setPlaceholderText("Fritz!Box Passwort")
        self.txt_pass.setToolTip(
            "FRITZ!Box-Passwort; wird lokal geschützt gespeichert (Windows DPAPI bzw. verschlüsselt mit 0600-Rechten)."
        )

        self.lbl_bound_box = QLabel("")
        self.lbl_bound_box.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_bound_box.setWordWrap(True)
        self.lbl_bound_box.setStyleSheet("color: #8E9297; font-size: 8.5pt;")

        self.btn_test_conn = QPushButton(" Verbindung && Login testen")
        self.btn_test_conn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_test_conn.setToolTip(
            "Prüft UPnP-Erreichbarkeit, Heim-Router-Bindung (UDN) und – falls aktiviert – den Fritz!OS-Login."
        )
        self.btn_test_conn.clicked.connect(self._on_test_connection)
        self.lbl_test_result = QLabel("")
        self.lbl_test_result.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_test_result.setWordWrap(True)
        self.lbl_test_result.setVisible(False)

        box_label_row = QHBoxLayout()
        lbl_box_title = QLabel("Heim-Router Bindung:")
        lbl_box_title.setStyleSheet("font-weight: bold; color: #E0E4E8; font-size: 8.5pt;")
        tooltip_binding = (
            "Schützt dein Passwort: Das Widget sendet Zugangsdaten ausschließlich an deinen "
            "persönlichen Heim-Router. In fremden WLAN-Netzen (z. B. Büro, Hotel) wird der Login "
            "automatisch blockiert."
        )
        lbl_box_title.setToolTip(tooltip_binding)
        self.lbl_bound_box.setToolTip(tooltip_binding)
        box_label_row.addWidget(lbl_box_title)
        box_label_row.addWidget(self.lbl_bound_box, 1)

        btn_row = QHBoxLayout()
        btn_row.addWidget(self.btn_test_conn)
        btn_row.addStretch(1)

        login_form.addRow(self.chk_guest)
        login_form.addRow("Fritz!Box Benutzer:", self.txt_user)
        login_form.addRow("Fritz!Box Passwort:", self.txt_pass)
        login_form.addRow(box_label_row)
        login_form.addRow(btn_row)
        login_form.addRow(self.lbl_test_result)
        fritz_layout.addWidget(login_group)
        fritz_layout.addStretch(1)
        return tab_fritz

    def _on_auto_link_toggled(self, checked: bool) -> None:
        self.spin_max_down.setEnabled(not checked)
        self.spin_max_up.setEnabled(not checked)

    def _on_guest_toggled(self, checked: bool) -> None:
        self.txt_user.setEnabled(checked)
        self.txt_pass.setEnabled(checked)

    def _on_test_connection(self) -> None:
        """Test UPnP reachability and Fritz!OS login and show immediate inline feedback."""
        host = self.txt_host.text().strip() or "fritz.box"
        port = self.spin_port.value()
        user = self.txt_user.text().strip()
        pwd = self.txt_pass.text()

        self.btn_test_conn.setEnabled(False)
        self.btn_test_conn.setText(" Teste Verbindung...")
        self.lbl_test_result.setVisible(True)
        self.lbl_test_result.setText("Verbindung wird geprüft...")
        self.lbl_test_result.setStyleSheet("color: #CCCCCC; font-size: 8pt;")
        QApplication.processEvents()

        try:
            # 1. Test basic UPnP reachability and discover box identity
            upnp_client = FritzUpnpClient(host=host, port=port, timeout=2.5)
            try:
                upnp_ok = bool(upnp_client._discover_endpoints())
            except Exception:
                upnp_ok = False

            if not upnp_ok:
                self.lbl_test_result.setText(f"✕ Fritz!Box unter '{host}:{port}' nicht erreichbar.")
                self.lbl_test_result.setStyleSheet("color: #FF5252; font-weight: bold; font-size: 8.5pt;")
                return

            # Update detected box info
            if upnp_client.box_udn:
                short_id = upnp_client.box_udn.split("-")[-1]
                box_name = upnp_client.box_name or "FRITZ!Box"
                self.lbl_bound_box.setText(f"Erkannt: {box_name} (ID: {short_id})")

            # 2. Test Fritz!OS Login if enabled (using resolved local gateway host)
            if self.chk_guest.isChecked():
                if not pwd:
                    self.lbl_test_result.setText("⚠ Bitte ein Passwort eingeben, um den Login zu testen.")
                    self.lbl_test_result.setStyleSheet("color: #FFAB00; font-weight: bold; font-size: 8.5pt;")
                    return

                client = FritzGuestMonitorClient(
                    host=upnp_client.host, username=user, password=pwd, timeout=4.0
                )
                try:
                    ok, msg, _block_time = client.test_login()
                finally:
                    client.logout(timeout=0.5)
                if ok:
                    if upnp_client.box_udn:
                        self.config.bound_box_udn = upnp_client.box_udn
                        self.config.bound_box_name = upnp_client.box_name
                        short_id = upnp_client.box_udn.split("-")[-1]
                        box_name = upnp_client.box_name or "FRITZ!Box"
                        self.lbl_bound_box.setText(f"✓ Gebunden an {box_name} (ID: {short_id})")
                        self.lbl_bound_box.setStyleSheet("color: #00E676; font-size: 8.5pt;")
                    self.lbl_test_result.setText(f"✓ {msg}")
                    self.lbl_test_result.setStyleSheet("color: #00E5FF; font-weight: bold; font-size: 8.5pt;")
                elif msg.startswith("Bitte noch"):
                    self.lbl_test_result.setText(f"⚠ {msg}")
                    self.lbl_test_result.setStyleSheet("color: #FFAB00; font-weight: bold; font-size: 8.5pt;")
                else:
                    self.lbl_test_result.setText(f"✕ {msg}")
                    self.lbl_test_result.setStyleSheet("color: #FF5252; font-weight: bold; font-size: 8.5pt;")
            else:
                self.lbl_test_result.setText("✓ UPnP erreichbar (Live-Traffic aktiv).")
                self.lbl_test_result.setStyleSheet("color: #00E5FF; font-weight: bold; font-size: 8.5pt;")
        finally:
            self.btn_test_conn.setEnabled(True)
            self.btn_test_conn.setText(" Verbindung && Login testen")
