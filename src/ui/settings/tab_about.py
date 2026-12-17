"""About tab builder, diagnostics report, bug report dialog, and self-update workers."""

from __future__ import annotations

import platform
import sys

from PySide6.QtCore import QObject, QSize, Qt, QThread, QTimer, QUrl, Signal, qVersion
from PySide6.QtGui import QDesktopServices, QIcon, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src import __version__
from src.config import get_app_dir, get_config_dir
from src.logger import build_github_issue_url, collect_diagnostics_report, get_log_dir
from src.ui.icons import create_ui_icon
from src.ui.tray import create_router_icon
from src.updater import (
    UpdateError,
    UpdateInfo,
    can_self_update,
    check_for_update,
    perform_update,
)


class _UpdateCheckWorker(QObject):
    """Background worker that queries GitHub Releases without blocking the UI."""

    finished = Signal(object)
    failed = Signal(str)

    def run(self) -> None:
        try:
            info = check_for_update(__version__)
        except UpdateError as exc:
            self.failed.emit(str(exc))
            return
        except Exception as exc:
            self.failed.emit(f"Unerwarteter Fehler bei der Update-Prüfung: {exc}")
            return
        self.finished.emit(info)


class _UpdateApplyWorker(QObject):
    """Background worker that downloads, verifies SHA256, and stages/applies the update."""

    progress = Signal(str, int, int)
    finished = Signal()
    failed = Signal(str)

    def __init__(self, info: UpdateInfo) -> None:
        super().__init__()
        self._info = info

    def run(self) -> None:
        try:
            perform_update(
                self._info,
                progress_cb=lambda stage, done, total: self.progress.emit(stage, done, total),
            )
        except UpdateError as exc:
            self.failed.emit(str(exc))
            return
        except Exception as exc:
            self.failed.emit(f"Update fehlgeschlagen: {exc}")
            return
        self.finished.emit()


class SettingsAboutMixin:
    """Mixin providing the 'Über' tab, diagnostics export, bug report, and self-updater."""

    def _build_about_tab(self) -> QWidget:
        """Build a sleek, compact 'Über' tab that fits without any scrollbar."""
        tab_about = QWidget()
        about_layout = QVBoxLayout(tab_about)
        about_layout.setContentsMargins(10, 10, 10, 10)
        about_layout.setSpacing(10)

        # 1. Hero / App Identity Group
        hero_group = QGroupBox("Über TrafficBox")
        hero_vlayout = QVBoxLayout(hero_group)
        hero_vlayout.setContentsMargins(12, 10, 12, 10)
        hero_vlayout.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setSpacing(12)

        lbl_app_icon = QLabel()
        lbl_app_icon.setPixmap(create_router_icon(True).pixmap(QSize(36, 36)))
        lbl_app_icon.setFixedSize(38, 38)
        lbl_app_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top_row.addWidget(lbl_app_icon)

        title_col = QVBoxLayout()
        title_col.setSpacing(3)

        name_badge_row = QHBoxLayout()
        name_badge_row.setSpacing(8)
        lbl_app_name = QLabel("TrafficBox")
        lbl_app_name.setStyleSheet("font-size: 12pt; font-weight: bold;")
        self.lbl_about_version = QLabel(f"v{__version__}")
        self.lbl_about_version.setStyleSheet(
            "color: #00E5FF; background-color: rgba(0, 229, 255, 0.12); "
            "border: 1px solid rgba(0, 229, 255, 0.4); border-radius: 6px; "
            "padding: 1px 7px; font-weight: bold; font-size: 8.5pt;"
        )
        name_badge_row.addWidget(lbl_app_name)
        name_badge_row.addWidget(self.lbl_about_version)
        name_badge_row.addStretch(1)

        is_dark_pal = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        gh_col = "#E2E8F0" if is_dark_pal else "#1E293B"
        gh_pix_sm = create_ui_icon("github", gh_col, 14)

        author_row = QHBoxLayout()
        author_row.setContentsMargins(0, 0, 0, 0)
        author_row.setSpacing(5)
        lbl_gh_icon = QLabel()
        lbl_gh_icon.setPixmap(gh_pix_sm)
        lbl_gh_icon.setFixedSize(14, 14)
        self.lbl_about_author = QLabel("von <b>WhiteSephi</b>")
        self.lbl_about_author.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_about_author.setStyleSheet("color: #94A3B8; font-size: 8.5pt;")
        author_row.addWidget(lbl_gh_icon)
        author_row.addWidget(self.lbl_about_author)
        author_row.addStretch(1)

        lbl_tagline = QLabel(
            "Schlankes Live-Desktop-Widget für Router-Traffic (UPnP), PC-Anteil, Ping, Jitter & DNS."
        )
        lbl_tagline.setWordWrap(True)
        lbl_tagline.setStyleSheet("color: #8E9297; font-size: 8.5pt;")

        title_col.addLayout(name_badge_row)
        title_col.addLayout(author_row)
        title_col.addWidget(lbl_tagline)
        top_row.addLayout(title_col, 1)
        hero_vlayout.addLayout(top_row)

        # Quick Action Buttons (2x2 grid prevents horizontal clipping on narrow windows)
        links_grid = QGridLayout()
        links_grid.setSpacing(6)

        self.btn_about_github = QPushButton(" GitHub")
        self.btn_about_github.setIcon(QIcon(gh_pix_sm))
        self.btn_about_github.setIconSize(QSize(14, 14))
        self.btn_about_github.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_about_github.setToolTip(self.GITHUB_REPO_URL)
        self.btn_about_github.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(self.GITHUB_REPO_URL))
        )

        self.btn_about_releases = QPushButton("🚀 Releases")
        self.btn_about_releases.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_about_releases.setToolTip(self.GITHUB_RELEASES_URL)
        self.btn_about_releases.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(self.GITHUB_RELEASES_URL))
        )

        self.btn_about_issues = QPushButton("🐛 Fehler melden")
        self.btn_about_issues.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_about_issues.setToolTip(
            "Öffnet die GitHub-Issue-Seite (optional mit anonymisiertem Diagnose-Bericht)."
        )
        self.btn_about_issues.clicked.connect(self._on_report_bug_clicked)

        links_grid.addWidget(self.btn_about_github, 0, 0)
        links_grid.addWidget(self.btn_about_releases, 0, 1)
        links_grid.addWidget(self.btn_about_issues, 1, 0, 1, 2)
        hero_vlayout.addLayout(links_grid)
        about_layout.addWidget(hero_group)

        # 2. Software-Update Group
        update_group = QGroupBox("Software-Update")
        update_layout = QVBoxLayout(update_group)
        update_layout.setContentsMargins(12, 10, 12, 10)
        update_layout.setSpacing(6)

        update_btn_row = QHBoxLayout()
        update_btn_row.setSpacing(8)
        self.btn_check_update = QPushButton("🔄 Nach Updates suchen")
        self.btn_check_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_check_update.setToolTip(
            "Prüft manuell auf GitHub Releases, ob eine neuere Version vorliegt."
        )
        self.btn_check_update.clicked.connect(self._on_check_update_clicked)

        self.btn_install_update = QPushButton("⬇ Jetzt aktualisieren && neu starten")
        self.btn_install_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_install_update.setVisible(False)
        self.btn_install_update.clicked.connect(self._on_install_update_clicked)

        update_btn_row.addWidget(self.btn_check_update)
        update_btn_row.addWidget(self.btn_install_update)
        update_btn_row.addStretch(1)
        update_layout.addLayout(update_btn_row)

        self.lbl_update_status = QLabel("")
        self.lbl_update_status.setWordWrap(True)
        self.lbl_update_status.setVisible(False)
        self.lbl_update_status.setStyleSheet("color: #8E9297; font-size: 8.5pt;")
        update_layout.addWidget(self.lbl_update_status)

        about_layout.addWidget(update_group)

        # 3. Diagnose, Logs & Ordner (gebündelt an einem Ort)
        diag_group = QGroupBox("Diagnose, Logs && Ordner")
        diag_layout = QVBoxLayout(diag_group)
        diag_layout.setContentsMargins(12, 10, 12, 10)
        diag_layout.setSpacing(6)

        self.chk_debug_logging = QCheckBox("Erweitertes Debug-Logging aktivieren")
        self.chk_debug_logging.setToolTip(
            "Schreibt detaillierte Diagnose-Ereignisse in eine rotierende Log-Datei "
            "(max. 3 MB, ohne Passwörter, Benutzernamen oder private IP-Adressen)."
        )
        diag_layout.addWidget(self.chk_debug_logging)

        diag_btn_grid = QGridLayout()
        diag_btn_grid.setSpacing(6)

        self.btn_open_app_dir = QPushButton("📂 Programmordner")
        self.btn_open_app_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_app_dir.setToolTip(
            f"Öffnet das aktuelle Programmverzeichnis im Dateimanager ({get_app_dir()})."
        )
        self.btn_open_app_dir.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(get_app_dir())))
        )

        self.btn_about_config_dir = QPushButton("📂 Konfig-Ordner")
        self.btn_about_config_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_about_config_dir.setToolTip("Öffnet den Konfigurationsordner im Dateimanager.")
        self.btn_about_config_dir.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(get_config_dir())))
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

        diag_btn_grid.addWidget(self.btn_open_app_dir, 0, 0)
        diag_btn_grid.addWidget(self.btn_about_config_dir, 0, 1)
        diag_btn_grid.addWidget(self.btn_open_logs, 1, 0)
        diag_btn_grid.addWidget(self.btn_copy_diag, 1, 1)
        diag_layout.addLayout(diag_btn_grid)
        about_layout.addWidget(diag_group)

        # 4. Compact System & Legal Info Group (QGridLayout respects heightForWidth for wrapped labels)
        info_group = QGroupBox("System-Diagnose && Rechtliches")
        info_grid = QGridLayout(info_group)
        info_grid.setContentsMargins(12, 12, 12, 10)
        info_grid.setHorizontalSpacing(14)
        info_grid.setVerticalSpacing(6)
        info_grid.setColumnStretch(1, 1)

        is_frozen = getattr(sys, "frozen", False)
        build_mode = "Binary" if is_frozen else "Source"
        cfg_dir = get_config_dir()
        is_portable = cfg_dir.name.lower() == "local"
        storage_mode = "Portabel (local/)" if is_portable else "Systemprofil"

        lbl_sys_val = QLabel(
            f"{platform.system()} {platform.release()} ({platform.machine()}) • "
            f"Python {platform.python_version()} • Qt {qVersion()} • {build_mode}"
        )
        lbl_sys_val.setWordWrap(True)
        lbl_sys_val.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lbl_sys_val.setStyleSheet("font-size: 8.5pt;")

        lbl_cfg_val = QLabel(storage_mode)
        lbl_cfg_val.setWordWrap(True)
        lbl_cfg_val.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lbl_cfg_val.setToolTip(f"Pfad: {cfg_dir}")
        lbl_cfg_val.setStyleSheet("font-size: 8.5pt;")

        lbl_notes = QLabel(
            "Open Source (MIT) • Keine Telemetrie (externe Prüfungen optional)<br>"
            "<span style='color: #8E9297;'>Kein Produkt der FRITZ! GmbH (ehem. AVM).</span>"
        )
        lbl_notes.setWordWrap(True)
        lbl_notes.setTextFormat(Qt.TextFormat.RichText)
        lbl_notes.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lbl_notes.setStyleSheet("font-size: 8.5pt;")

        for row_idx, (key_text, val_lbl) in enumerate(
            [
                ("Laufzeit:", lbl_sys_val),
                ("Speicherort:", lbl_cfg_val),
                ("Hinweise:", lbl_notes),
            ]
        ):
            lbl_key = QLabel(key_text)
            lbl_key.setStyleSheet("font-size: 8.5pt;")
            info_grid.addWidget(lbl_key, row_idx, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            info_grid.addWidget(val_lbl, row_idx, 1)

        about_layout.addWidget(info_group)

        about_layout.addStretch(1)
        return tab_about

    def _copy_diagnostics_to_clipboard(self) -> None:
        """Copy an anonymized system & log diagnostics report to the clipboard."""
        report = collect_diagnostics_report(self.config, qt_version=qVersion())
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(report)
        QMessageBox.information(
            self,
            "Diagnose-Bericht kopiert",
            "Der anonymisierte Diagnose-Bericht wurde in die Zwischenablage kopiert.\n"
            "Passwörter, Benutzernamen und private IP-Adressen wurden automatisch entfernt.",
        )

    def _on_report_bug_clicked(self) -> None:
        """Ask the user whether to include anonymized diagnostics before opening GitHub Issues."""
        report = collect_diagnostics_report(self.config, qt_version=qVersion())

        dlg = QDialog(self)
        dlg.setWindowTitle("Fehler auf GitHub melden")
        dlg.resize(560, 400)
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        lbl_intro = QLabel(
            "Möchtest du die folgenden anonymisierten System- und Log-Daten an deinen "
            "GitHub-Fehlerbericht anhängen?\n"
            "Es findet kein automatischer Upload statt — du kannst den Bericht auf GitHub "
            "vor dem Absenden prüfen und bearbeiten."
        )
        lbl_intro.setWordWrap(True)
        layout.addWidget(lbl_intro)

        preview = QPlainTextEdit()
        preview.setReadOnly(True)
        preview.setPlainText(report)
        preview.setStyleSheet("font-family: Consolas, monospace; font-size: 8.5pt;")
        layout.addWidget(preview, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_with_diag = QPushButton("Mit Diagnose-Daten auf GitHub melden")
        btn_with_diag.setDefault(True)
        btn_without_diag = QPushButton("Ohne Diagnose-Daten öffnen")
        btn_cancel = QPushButton("Abbrechen")

        choice = {"mode": "cancel"}

        def _accept_with_diag() -> None:
            choice["mode"] = "with_diag"
            dlg.accept()

        def _accept_without_diag() -> None:
            choice["mode"] = "without_diag"
            dlg.accept()

        btn_with_diag.clicked.connect(_accept_with_diag)
        btn_without_diag.clicked.connect(_accept_without_diag)
        btn_cancel.clicked.connect(dlg.reject)

        btn_row.addStretch(1)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_without_diag)
        btn_row.addWidget(btn_with_diag)
        layout.addLayout(btn_row)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        if choice["mode"] == "without_diag":
            QDesktopServices.openUrl(QUrl(self.GITHUB_ISSUES_URL))
            return

        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(report)

        issue_url, truncated = build_github_issue_url(report, self.GITHUB_ISSUES_URL)
        QDesktopServices.openUrl(QUrl(issue_url))
        if truncated:
            QMessageBox.information(
                self,
                "Diagnose-Bericht in Zwischenablage",
                "Da der Log-Ausschnitt sehr lang war, wurde der vollständige Diagnose-Bericht "
                "zusätzlich in die Zwischenablage kopiert (auf GitHub mit Strg+V einfügbar).",
            )

    def _cleanup_update_thread(self) -> None:
        """Stop and detach any running background update thread cleanly."""
        if self._update_thread is not None:
            if self._update_thread.isRunning():
                self._update_thread.quit()
                self._update_thread.wait(1500)
            self._update_thread = None
            self._update_worker = None

    def _on_check_update_clicked(self) -> None:
        """Start a non-blocking GitHub Release check on the 'Über' tab."""
        if self._update_thread is not None and self._update_thread.isRunning():
            return

        self.btn_check_update.setEnabled(False)
        self.btn_install_update.setVisible(False)
        self.lbl_update_status.setVisible(True)
        self.lbl_update_status.setText("Suche auf GitHub nach neuer Version...")
        self.lbl_update_status.setStyleSheet("color: #CCCCCC; font-size: 8.5pt;")

        thread = QThread(self)
        worker = _UpdateCheckWorker()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_check_update_finished)
        worker.failed.connect(self._on_check_update_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._on_update_thread_finished)
        self._update_thread = thread
        self._update_worker = worker
        thread.start()

    def _on_update_thread_finished(self) -> None:
        self._update_thread = None
        self._update_worker = None

    def _on_check_update_finished(self, info: UpdateInfo) -> None:
        self.btn_check_update.setEnabled(True)
        self.lbl_update_status.setVisible(True)
        self._latest_update_info = info

        if not info.is_update_available:
            self.btn_install_update.setVisible(False)
            self.lbl_update_status.setText(
                f"✓ TrafficBox v{info.current_version} ist auf dem neuesten Stand."
            )
            self.lbl_update_status.setStyleSheet("color: #00E676; font-size: 8.5pt;")
            return

        can_update, reason = can_self_update()
        if can_update and info.asset_url and info.checksums_url:
            self.lbl_update_status.setText(
                f"Neue Version v{info.latest_version} verfügbar!"
            )
            self.lbl_update_status.setStyleSheet("color: #00E5FF; font-weight: bold; font-size: 8.5pt;")
            self.btn_install_update.setVisible(True)
            self.btn_install_update.setEnabled(True)
        else:
            self.btn_install_update.setVisible(False)
            detail = reason or f"Kein passendes Release-Paket ({info.asset_name}) gefunden."
            self.lbl_update_status.setText(
                f"Neue Version v{info.latest_version} verfügbar — {detail} "
                "Nutze oben 'Releases' für den manuellen Download."
            )
            self.lbl_update_status.setStyleSheet("color: #FFAB00; font-size: 8.5pt;")

    def _on_check_update_failed(self, error_msg: str) -> None:
        self.btn_check_update.setEnabled(True)
        self.btn_install_update.setVisible(False)
        self.lbl_update_status.setVisible(True)
        self.lbl_update_status.setText(f"✕ {error_msg}")
        self.lbl_update_status.setStyleSheet("color: #FF5252; font-size: 8.5pt;")

    def _on_install_update_clicked(self) -> None:
        """Confirm and run SHA256-verified download + self-update + restart."""
        info = self._latest_update_info
        if info is None or not info.is_update_available:
            return
        if self._update_thread is not None and self._update_thread.isRunning():
            return

        confirm_box = QMessageBox(self)
        confirm_box.setIcon(QMessageBox.Icon.Question)
        confirm_box.setWindowTitle("Update installieren")
        confirm_box.setText(
            f"TrafficBox v{info.latest_version} jetzt herunterladen und das Widget automatisch neu starten?"
        )
        btn_yes = confirm_box.addButton("Ja, aktualisieren", QMessageBox.ButtonRole.YesRole)
        confirm_box.addButton("Abbrechen", QMessageBox.ButtonRole.NoRole)
        confirm_box.setDefaultButton(btn_yes)
        confirm_box.exec()
        if confirm_box.clickedButton() is not btn_yes:
            return

        self.btn_check_update.setEnabled(False)
        self.btn_install_update.setEnabled(False)
        self.lbl_update_status.setVisible(True)
        self.lbl_update_status.setText("Lade Prüfsummen herunter...")
        self.lbl_update_status.setStyleSheet("color: #00E5FF; font-size: 8.5pt;")

        thread = QThread(self)
        worker = _UpdateApplyWorker(info)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_update_progress)
        worker.finished.connect(self._on_install_update_finished)
        worker.failed.connect(self._on_install_update_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._on_update_thread_finished)
        self._update_thread = thread
        self._update_worker = worker
        thread.start()

    def _on_update_progress(self, stage: str, done: int, total: int) -> None:
        if stage == "checksums":
            self.lbl_update_status.setText("Lade SHA256-Prüfsummen...")
        elif stage == "download":
            if total > 0:
                pct = min(100, int(done * 100 / total))
                mb_done = done / (1024 * 1024)
                mb_total = total / (1024 * 1024)
                self.lbl_update_status.setText(
                    f"Lade Update herunter: {pct}% ({mb_done:.1f} / {mb_total:.1f} MB)..."
                )
            else:
                mb_done = done / (1024 * 1024)
                self.lbl_update_status.setText(f"Lade Update herunter ({mb_done:.1f} MB)...")
        elif stage == "verify":
            self.lbl_update_status.setText("Prüfe SHA256-Signatur...")
        elif stage == "apply":
            self.lbl_update_status.setText("Installiere Update und starte neu...")

    def _on_install_update_finished(self) -> None:
        self.lbl_update_status.setVisible(True)
        self.lbl_update_status.setText("✓ Update bereit — TrafficBox startet neu...")
        self.lbl_update_status.setStyleSheet("color: #00E676; font-weight: bold; font-size: 8.5pt;")
        self._save_geometry_to_config()
        self.config.save()
        self.hide()
        quit_cb = self._on_request_quit or QApplication.quit
        QTimer.singleShot(150, quit_cb)

    def _on_install_update_failed(self, error_msg: str) -> None:
        self.btn_check_update.setEnabled(True)
        self.btn_install_update.setEnabled(True)
        self.lbl_update_status.setVisible(True)
        self.lbl_update_status.setText(f"✕ {error_msg}")
        self.lbl_update_status.setStyleSheet("color: #FF5252; font-size: 8.5pt;")
        QMessageBox.warning(self, "Update fehlgeschlagen", error_msg)
