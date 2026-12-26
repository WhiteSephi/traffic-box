# Changelog

Alle relevanten Änderungen an diesem Projekt werden in dieser Datei dokumentiert.
Das Format basiert auf [Keep a Changelog](https://keepachangelog.com/de/1.0.0/),
und dieses Projekt folgt [Semantic Versioning](https://semver.org/lang/de/).

## [1.8.4] - 2026-12-26
### Fixed
- **Windows-Mindestbreite der Netzwerk-Vergleichstabelle (`src/ui/ping_history_insights_view.py`):**
  - Setzt `QSizePolicy.Policy.Ignored` auf die Zellen-Labels in `_cmp_grid`, damit die 5-spaltige Tabelle unter Windows `minimumSizeHint()` nicht mehr über 460 px hinaus aufzieht.

## [1.8.3] - 2026-12-26
### Fixed
- **Windows-Mindestbreite für Netzwerk-Filter & Analyse-Überschriften (`src/ui/ping_history_view.py`, `src/ui/ping_history_insights_view.py`):**
  - Begrenzt die Mindestbreite der `cmb_network_mode`-ComboBox (`AdjustToMinimumContentsLengthWithIcon`, `minimumContentsLength=10`) sowie der Überschriften im Analyse-Tab, damit `PingHistoryTab` auch unter Windows sicher unter 460 px bleibt.

## [1.8.2] - 2026-12-26
### Fixed
- **Windows-Mindestbreite im Analyse-Tab (`src/ui/ping_history_insights_view.py`):**
  - Begrenzt die `minimumSizeHint`-Breite der `QProgressBar`-Balken und Labels im 2×2-Teilbewertungs-Grid sowie in der Netzwerk-Vergleichstabelle (`setMinimumWidth(0)` / `QSizePolicy.Policy.Ignored`), damit `PingHistoryTab` auch unter Windows (`QWindowsVistaStyle`) sauber unter 460 px Mindestbreite bleibt.
  - Korrigiert das doppelte `&` in der Überschrift `Auffälligkeiten & Insights`.

## [1.8.1] - 2026-12-26
### Fixed
- **Kompaktere Segment-Buttons im Langzeit-Verlauf (`src/ui/ping_history_view.py`):**
  - Kürzt die Beschriftungen von `Verlauf & Profil` / `Störungs-Chronik` auf `Verlauf` / `Chronik` / `Analyse` (mit Tooltips), damit die Kopfzeile auch zusammen mit dem Netzwerk-Filter auf Windows sauber unter 460 px Mindestbreite bleibt.

## [1.8.0] - 2026-12-26
### Added
- **Langzeit-Analyse, Qualitäts-Score & Anomalie-Erkennung (`src/api/ping_history_insights.py`, `src/ui/ping_history_insights_view.py`, `src/ui/ping_history_view.py`):**
  - Neuer dritter Unter-Tab **`Analyse`** im Langzeit-Verlauf (rein lokal & offline auf Basis von `ping_history.db`, ohne externe APIs):
    - **Leitungs-Score (`A+`–`F`, 0–100 Punkte)** mit vier Teilbewertungen (*Latenz & Gaming*, *Stabilität & Calls*, *Verlust & Uptime*, *Bufferbloat*) sowie persönlichem Normalbereich (`p10–p90`).
    - **Automatische Insights & Ausreißer-Erkennung:** Robuste Baseline (Median & MAD), Abend-/Stoßzeiten-Check (18–23 Uhr vs. Tag), Bufferbloat-Delta (Ruhelast vs. Last), Vorperioden-Trend, DNS-Hinweis sowie Top-Ausreißer-Phasen inkl. automatischer `LAN/WLAN`- vs. `ISP/Strecke`-Zuordnung.
    - **Netzwerk-Vergleich:** Stellt `Heimnetz`, `Unterwegs` und `VPN` bei mindestens zwei Modi mit Daten tabellarisch gegenüber und weist den realen VPN-Latenz-Overhead gegenüber dem Heimnetz aus.
- **Normalbereich-Band & Ausreißer-Markierung im Verlaufs-Graph (`src/ui/ping_history_charts.py`):**
  - Zeichnet den persönlichen `p10–p90`-Normalbereich dezent als Hintergrundband im Ping-Graphen, hebt Ausreißer-Buckets mit einem amberfarbenen Ring hervor und zeigt im Hover-Tooltip die Abweichung über dem Normalwert an.

## [1.7.1] - 2026-12-26
### Fixed
- **Korrekte Beschriftung des UPnP-Gesamtzählers (`src/ui/online_counter_view.py`, `src/ui/widget.py`):**
  - Benennt den kumulativen 64-Bit-UPnP-Zähler (`NewX_AVM_DE_TotalBytesReceived64` / `NewX_AVM_DE_TotalBytesSent64`) in der Zähler-Ansicht und im Router-Tooltip von „Seit Verbindung“ auf **„Seit Router-Start“** um und entfernt dort die davon unabhängige WAN-Verbindungsdauer (`NewUptime`), da der Zähler bei einer normalen Neuverbindung nicht zurückgesetzt wird.

## [1.7.0] - 2026-12-26
### Added
- **VPN-Header-Umschalter `🔒 VPN | Lokal` (Segmented Switch, Stil A) (`src/ui/widget.py`, `src/api/models.py`, `src/api/worker.py`):**
  - Zeigt bei aktivem VPN mit erreichbarer Heim-FRITZ!Box automatisch einen kompakten, HiDPI- und theme-fähigen Umschalter `🔒 VPN | Lokal` direkt neben dem Titel im Header an (bleibt ohne VPN ausgeblendet).
  - Ist ein VPN aktiv, ohne dass die Heim-FRITZ!Box erreichbar ist, erscheint ein kompaktes, nicht-umschaltbares `🔒 VPN`-Badge im Header.
  - **Zweistufiger Lokal-Modus (`src/api/worker.py`, `src/api/upnp_client.py`):** Bei Auswahl von `Lokal` prüft TrafficBox zunächst rein lesend (ohne Passwort-Login, mit Foreign-Box-Schutz) das physische Standard-Gateway auf eine lokale FRITZ!Box und fällt andernfalls nahtlos auf den lokalen PC-Netzwerkadapter mit dynamisch geschätzter Leitungskapazität zurück (`Dyn.-Skala`).
  - **Parallele 60s-Graph-Ringpuffer (`src/ui/graph_canvas.py`):** Hält die Zeitreihen für `VPN` und `Lokal` parallel im Hintergrund warm, sodass beim Umschalten sofort eine Kurve sichtbar ist; beim Trennen des VPN wird automatisch auf `vpn` zurückgesetzt.

### Fixed
- **Keine Doppelzählung bei aktivem VPN im lokalen Adapter-Monitor (`src/api/local_traffic.py`):** Trennt unter Linux und Windows physische Schnittstellen von VPN-/Tunnel-Interfaces und summiert nur noch die physischen Adapter, sobald mindestens einer aktiv ist.

## [1.6.4] - 2026-12-19
### Added
- **Monitor-Gedächtnis & Live-Monitor-Wechsel (`src/ui/screen_placement.py`, `src/config.py`, `src/ui/widget.py`, `src/ui/widget_window.py`):**
  - Speichert neben `pos_x`/`pos_y` automatisch eine stabile Monitor-Kennung (`preferred_screen` via Hersteller/Modell/Seriennummer bzw. OS-Monitorname) sowie die relative Position innerhalb dieses Monitors (`screen_offset_x`, `screen_offset_y`).
  - Reagiert zur Laufzeit (350-ms-Debounce auf `screenAdded`, `screenRemoved`, `primaryScreenChanged`, `availableGeometryChanged`): Fehlt der Wunsch-Monitor, weicht das Widget temporär auf den Hauptbildschirm aus, ohne die Wunsch-Position zu überschreiben; kehrt der Monitor zurück, wandert TrafficBox automatisch wieder an seinen Platz (auch bei geänderter Monitor-Anordnung).
  - Neuer Kontext-/Tray-Menü-Eintrag **„Position zurücksetzen“** holt das Widget jederzeit sofort auf den Hauptbildschirm zurück.

### Fixed
- **Off-Screen-Schutz & Multi-Monitor-Koordinaten (`src/ui/screen_placement.py`, `src/config.py`):**
  - Unterstützt negative Koordinaten für Monitore links/oberhalb des Hauptbildschirms und prüft echte Mindestsichtbarkeit (≥ 40×40 px Schnittfläche statt 1-Pixel-`intersects()`), sodass das Widget nach Monitor-Wechseln nicht mehr am Bildschirmrand verschwindet.

## [1.6.3] - 2026-12-18
### Fixed
- **Asynchrones Gastnetz- & Online-Zähler-Polling (`src/api/worker.py`):**
  - Lagert die langsame Fritz!OS-WebUI-Abfrage (`fetch_guest_rates_bps`, `fetch_online_counters`) in einen nicht-blockierenden Single-Flight-Hintergrund-Thread (`TrafficBoxGuestPoll`, Intervall 2 s bzw. 15 s für Zähler) aus.
  - Der Haupt-Poll (`UPnP + Ping + Local-PC`) wartet nicht mehr auf träge `data.lua`-Antworten der FRITZ!Box (z. B. 2,5–3,2 s) und hält so auch bei aktivem Gastnetz-Monitor den exakten 1-Sekunden-Takt im Live-Graph.

## [1.6.2] - 2026-12-18
### Added
- **Slow-Poll-Diagnose & Fehler-Logging (`src/api/worker.py`, `src/api/fritz_monitor.py`):**
  - Loggt langsame Polling-Zyklen (`≥ 1,5 s`) automatisch als `WARNING` mit Aufschlüsselung der Teilzeiten (`upnp`, `guest`, `counters`, `ping`, `local`, `metered`) in `trafficbox.log`.
  - Protokolliert fehlgeschlagene Fritz!OS-WebUI-Aufrufe (`_ensure_session`, `fetch_online_counters`, `fetch_guest_rates_bps`) im Debug-Log (`trafficbox.fritz_monitor`).

### Fixed
- **Polling-Timer-Aliasing (`src/ui/widget.py`, `src/ui/widget_window.py`):**
  - Stellt `_poll_timer` von einem starren periodischen Timer auf einen **SingleShot-Deadline-Timer** um, der den nächsten Tick relativ zum Startzeitpunkt des letzten Polls plant (`max(MIN_POLL_GAP_SEC, interval - elapsed)`). Damit kippt ein 1-Sekunden-Intervall nicht mehr in einen harten 2-Sekunden-Takt, wenn ein Zyklus knapp über 1,0 s dauert.
- **Online-Zähler Retry-Cooldown (`src/api/worker.py`):**
  - Begrenzt erneute Versuche von `fetch_online_counters()` nach einem Fehlschlag über `COUNTER_RETRY_COOLDOWN_SEC` (30 s), statt den Abruf bei jedem einzelnen Tick zu wiederholen.

## [1.6.1] - 2026-12-17
### Changed
- **Kontextmenü & Darstellungsmodi (`src/ui/widget_window.py`, `src/ui/widget.py`):**
  - Bündelt die drei exklusiven Darstellungsmodi (*Standard*, *Kompakt-Modus*, *Nur-Graph-Modus*) im neuen Untermenü **„Ansichtsmodus“** und entfernt den redundanten Top-Level-Schalter *„Footer-Zähler anzeigen“* (vollständig über *„Footer-Zähler (Zeitraum) → Ausblenden“* abgedeckt).
  - Hält *Zähler*-Ansicht und *Nur-Graph-Modus* beim Umschalten konsistent (*Nur-Graph-Modus* wechselt zurück zum Graphen; Klick auf *Zähler* beendet *Nur-Graph-Modus*).
- **Einstellungen klarer gegliedert (`src/ui/settings/tabs_general_fritz.py`, `src/ui/settings/tabs_display_network.py`, `src/ui/settings/tab_about.py`, `src/ui/settings_dlg.py`):**
  - Verschiebt das globale **Aktualisierungsintervall** sowie die bisher versteckte Option **„Verbindungs-Tooltip im Widget anzeigen“** (`show_connection_tooltip`) auf den Reiter **Allgemein**.
  - Verschiebt **„Lokalen PC-Traffic als Fallback nutzen“** direkt in die Verbindungsgruppe auf den Reiter **FRITZ!Box**.
  - Macht das **Graph-Zeitfenster (`history_seconds`, 10–600 s)** direkt unter **Anzeige → Graph-Skalierung** konfigurierbar.
  - Bündelt **Debug-Logging**, **Programmordner**, **Konfig-Ordner**, **Log-Ordner** und **Diagnose-Bericht** an einem zentralen Ort im Reiter **Über**.
- **Langzeitstatistik-Kopf entschlackt (`src/ui/ping_history_view.py`):**
  - Fasst die Filter- und Overlay-Leiste kompakter zusammen (spart eine komplette Steuerzeile oberhalb der KPI-Karten) und entfernt den destruktiven **`Löschen`**-Button aus der täglichen Filterzeile (weiterhin sicher unter *Einstellungen → Netzwerk → Ping & Langzeitstatistik* erreichbar).

### Fixed
- **Einstellungen → Tab-Reset (`src/ui/settings_dlg.py`):** `_reset_single_tab(0)` (*Allgemein*) setzt nun korrekt die Felder des Reiters *Allgemein* zurück und verändert nicht mehr versehentlich die Deckkraft auf dem Reiter *Anzeige*.

## [1.6.0] - 2026-12-17
### Added
- **Neugestalteter Tab „Aktuelle Diagnose“ (`src/ui/health_live_widgets.py`, `src/ui/health_dialog.py`, `src/api/models.py`):**
  - Neue horizontale **4-Stufen-Verbindungskette** (`PC → 1. Gateway → 2. Internet → 3. DNS → 4. Qualität`) mit farbigem Stufenstatus, sichtbarer Unterbrechungsmarkierung bei Störungen und einem dezenten, animierten **Prüfpuls** (pausiert automatisch bei geschlossenem Dialog/anderem Tab mit 0 % CPU-Last; beschleunigt einmalig bei *„Jetzt prüfen“*).
  - **2×2-Kartenraster** mit verständlichen deutschen Beschriftungen, farbigen Akzent-Leisten, Status-Pills, Tooltips und eingebetteten **Schwellenwert-Balken (`MetricThresholdBar`)**, die aktuelle DNS-, Ping-(p85)- und Jitter-Werte direkt gegen den gelernten Normalwert (weißer Strich) und die Warnschwelle (gelber Strich) visualisieren.
  - **Netzwerk-Kontext- & `Mobilfunk`-Flag (`src/api/network_context.py`, `src/api/worker.py`, `src/ui/widget.py`, `src/ui/health_dialog.py`):** Erkennt getaktete Verbindungen / Handy-Hotspots rein lokal über das Betriebssystem (Linux: `/sys/class/net` + `nmcli GENERAL.METERED`, Windows: WinRT `ConnectionCost`, gecacht alle 30 s) und zeigt **`Mobilfunk`** als zusätzliches Flag neben `Unterwegs` im Diagnose-Banner, in der Widget-Status-Pill (`✓ Unterwegs • Mobilfunk` / `✓ Mobilfunk`) und im Tooltip an.
- **Kontextabhängige Schwellenwerte für Unterwegs/Hotspot & VPN (`src/api/internet_health.py`, `src/api/worker.py`, `src/ui/widget.py`, `src/ui/health_dialog.py`):**
  - Verwendet im Modus `Unterwegs` (`remote`) und `VPN` gelockerte Warnschwellen, um typische Mobilfunk-/Hotspot-Spitzen ohne ständiges Status-Flapping abzufangen:
    - **Uncached-DNS (`DEGRADED`):** Warnung erst ab **500 ms** (Heimnetz unverändert 200 ms); DNS-Pill im Widget gelb ab **250 ms**, orange ab **500 ms** (Heimnetz: 100 ms / 200 ms).
    - **Ping & Jitter:** Angehobener Mindest-Korridor unterwegs/VPN (`p85 ≥ 250 ms` bzw. `3× Baseline`, `Jitter ≥ 60 ms` bzw. `3× Baseline`), während Paketverlust, Offline und echte DNS-Fehler unverändert streng gemeldet werden.
  - Setzt `BaselineTracker` und WAN-Fenster bei einem Wechsel des Netzwerkmodus (`local` ↔ `remote` ↔ `vpn`) automatisch zurück, damit keine alte Heimnetz-Baseline am Hotspot hängen bleibt.
  - Kontextgerechte Handlungstipps im Diagnose-Dialog für Mobilfunk-/Hotspot- und VPN-Verbindungen statt Heimnetz-/AdGuard-Hinweisen.

### Fixed
- **Footer-Pill & Scroll-Hintergrund Stylesheets (`src/ui/widget.py`, `src/ui/health_dialog.py`):** Doppelte schließende Klammer (`}}`) im `QLabel`-Stylesheet der Footer-Pill behoben (keine `Could not parse stylesheet of object QLabel(...)`-Warnungen mehr im Log), Kompaktmodus-Höhenberechnung (`_get_compact_height`) angepasst und dunklen ScrollArea-Hintergrund (`#1A2029`) konsistent abgesichert.

## [1.5.4] - 2026-12-15
### Fixed
- **Internet-Diagnose & DNS-Ausfall-Erkennung (`src/api/internet_health.py`, `src/ui/widget.py`, `src/ui/health_dialog.py`):**
  - Unterscheidet bei `DNS_ERROR` nun zwischen einer isolierten lokalen DNS-Störung und einem gleichzeitigen **IPv4-Ausfall bei intaktem IPv6** (`IPv4=0/2`, `IPv6=2/2`, `DNS=timeout`/Fehler): Zeigt in Status-Pill, Tooltip und Diagnose-Tipps **`IPv4 + DNS`** samt Hinweis auf einen möglichen DS-Lite-/AFTR- oder IPv4-Provider-Ausfall an.

## [1.5.3] - 2026-12-14
### Changed
- **Langzeitstatistik (`src/config.py`):** Aktiviert **„Pausen kürzen“** (`ping_history_compress_gaps`) standardmäßig (`True`).
### Fixed
- **Live-Graph & Polling-Queue (`src/ui/widget.py`, `src/api/worker.py`):**
  - Verhindert das Aufstauen von `QTimer`-Poll-Signalen in der Worker-Queue während längerer Netzwerk-/UPnP-Timeouts (`_poll_in_flight`-Guard + `MIN_POLL_GAP_SEC`), sodass die Timeline nach Ausfällen oder Standby nicht mehr im Zeitraffer nachgeholt wird.
- **Router-Ausfall & Heimnetz-Verortung (`src/api/network_context.py`, `src/api/worker.py`, `src/api/internet_health.py`, `src/ui/widget.py`, `src/ui/health_dialog.py`):**
  - Erhält bei einem plötzlichen Ausfall der zuvor erreichbaren Heim-FRITZ!Box den `Heimnetz`-Kontext (5 Minuten Kulanzzeit) statt sofort fälschlich auf `✓ Unterwegs` umzuschalten, und zeigt im Widget stattdessen `⚠ Box nicht erreichbar`.
  - Löst bei Verbindungsabbruch zur FRITZ!Box sofort eine Health-Probe aus, übernimmt den letzten Router-Fehler (z. B. `FRITZ!Box: HTTP 500`) in Diagnose & Störungs-Chronik samt Hinweis auf möglichen Router-Neustart/Ereignislog und verkürzt die Erholungszeit von `LAN-Problem` auf 2 saubere LAN-Pings in Folge.

## [1.5.2] - 2026-12-09
### Fixed
- **Diagnose-Dialog → Langzeitstatistik (`src/ui/ping_history_view.py`):**
  - Kompaktere Pill-Buttons (`— LAN`, `⋯ DNS`, `↹ Pausen kürzen`) mit `min-width: 0px` und schlankerem Padding, damit die Mindestbreite im Windows-Dialog zuverlässig unter 460 px bleibt.

## [1.5.1] - 2026-12-09
### Fixed
- **Diagnose-Dialog → Langzeitstatistik (`src/ui/ping_history_view.py`):**
  - Verschiebt den Umschalter **`↹ Pausen kürzen`** als kompakten Pill-Button in die Overlay-Zeile direkt über dem Diagramm (rechts neben *LAN-Ping* und *DNS-Latenz*), sodass die obere Filterzeile auch unter Windows bei schmalen Dialogbreiten (≤ 460 px) nicht zu breit wird.

## [1.5.0] - 2026-12-09
### Added
- **Langzeitstatistik – „Pausen kürzen“ (`src/config.py`, `src/ui/ping_history_charts.py`, `src/ui/ping_history_view.py`):**
  - Neue, dauerhaft in `config.json` gespeicherte Option **`Pausen kürzen`** (`ping_history_compress_gaps`) neben *„Nur Ruhelast“*.
  - Komprimiert längere Datenlücken (z. B. Laptop-Ruhezustand, Nachtpausen oder ausgefilterte Netze) auf schmale, abgedunkelte Trennstreifen mit gestrichelter Linie und kompakter Pausen-Dauer (z. B. `4h`, `2T`), während aktive Messphasen deutlich breiter und detailreicher dargestellt werden (inkl. exaktem Hover-Mapping und echten X-Achsen-Zeitstempeln).

## [1.4.1] - 2026-12-09
### Changed
- **Haupt-Widget Status-Pill (`src/ui/widget.py`):**
  - Ersetzt die missverständliche Beschriftung `⚡ Lokal • OK` (bzw. `⚡ Lokal (ohne Box)`) im mobilen/Fallback-Betrieb durch **`✓ Unterwegs`** (bzw. `⚡ Unterwegs`) und zeigt bei aktivem WireGuard/VPN **`✓ VPN`** (bzw. `⚡ VPN`). Im Heimnetz bleibt die Anzeige wie gewohnt bei **`✓ Stabil`**.

## [1.4.0] - 2026-12-09
### Added
- **Datenschutzfreundlicher Netzwerk-Kontext in der Langzeitstatistik (`src/api/network_context.py`, `src/api/ping_history.py`, `src/api/worker.py`, `src/ui/ping_history_view.py`, `src/ui/ping_history_charts.py`, `src/ui/health_dialog.py`):**
  - Klassifiziert Messungen und Störungs-Ereignisse automatisch und ohne Speicherung von SSIDs oder IPs in **`Heimnetz` (`local`)**, **`Unterwegs` (`remote`**, inkl. fremder FRITZ!Boxen über `is_foreign_box`) und **`VPN / Tunnel` (`vpn`)** (erkennt unter Linux auch benutzerdefinierte WireGuard-Interfaces über `/sys/class/net` `DEVTYPE=wireguard` / `ARPHRD_NONE` ohne Subprozesse sowie VPN-Adapter unter Windows).
  - Bestehende `ping_history.db`-Datenbanken werden automatisch per `ALTER TABLE` erweitert (`network_mode`, Alt-Daten bleiben als `Unbekannt` erhalten); der CSV-Export enthält nun ebenfalls die Spalte `network_mode`.
  - Neues **Netzwerk-Filter-Dropdown** (*Alle Netze / Heimnetz / Unterwegs / VPN / Tunnel*) im Tab *Langzeitstatistik*, das Verlauf, KPIs, Vorperioden-Vergleich, 00–23-Uhr-Tageszeitprofil, Störungs-Chronik und CSV-Exporte konsistent trennt.
  - Klarere VPN-Beschriftung im Hover-Tooltip des Verlaufsgraphen (*„FRITZ!Box (VPN)“* statt *„LAN-Ping“*), in den Chronik-Karten sowie in Stufe 1 der Live-Diagnose (*„FRITZ!Box (VPN) … UPnP & Sync OK (via VPN)“*).
### Fixed
- **Störungs-Chronik & Verfügbarkeit (`src/api/ping_history.py`):**
  - `query_health_events()` wendet den Filter *„Nur Ausfälle & DNS“* (`severe_only`) und den Netzwerk-Filter nun direkt in SQL *vor* `LIMIT` an und berechnet `uptime_pct`, `outage_events`, `total_downtime_sec` (mit Intervall-Merge gegen Überlappung) sowie `total_events` exakt über den gesamten Zeitraum statt nur über die letzten 200 Einträge.
  - Anti-Flapping in `record_health_status()`: Bei durchgehendem `degraded`-Status werden schnelle Tag-Wechsel (z. B. `Hoher Ping` ↔ `DNS langsam` oder `Verlust 78%` ↔ `Verlust 67%`) nicht mehr in Dutzende Einzel-Events zersplittert, sondern als eine Episode zusammengehalten (mit automatischer Eskalation auf das schwerste Symptom).
  - `PRAGMA journal_size_limit=1048576` (1 MB) und `PRAGMA wal_checkpoint(TRUNCATE)` beim 6-Stunden-Rollup sowie beim Schließen verhindern dauerhaft auf mehrere Megabyte anwachsende `ping_history.db-wal`-Dateien.
- **Filter-Combo in der Langzeitstatistik (`src/ui/ping_history_view.py`):**
  - `_selected_endpoint()` und `_selected_network_mode()` prüfen nun `isHidden()` statt `isVisible()`, sodass Filter auch vor dem ersten Anzeigen des Tabs zuverlässig greifen.

## [1.3.5] - 2026-12-01
### Fixed
- **Diagnose-Dialog → Langzeitstatistik (`src/ui/ping_history_view.py`):**
  - `_AdaptiveStackedWidget` nutzt nun intern ein `QVBoxLayout` mit `setVisible()` statt `QStackedLayout`, sodass versteckte *Störungs-Chronik*-Einträge die Gesamthöhe im `QScrollArea` nicht mehr auf über 2000 px aufblähen (KPI-Karten und Abstand über dem *Tageszeit-Profil* bleiben kompakt).
- **Diagnose-Dialog → Aktuelle Diagnose (`src/ui/health_dialog.py`):**
  - `QFormLayout` im Abschnitt *Messstufen (Live)* auf `ExpandingFieldsGrow` und expandierende Label-Breite umgestellt, damit Werte unter Linux/KDE Breeze nicht mehr schmal umgebrochen und vertikal abgeschnitten werden.
  - Fehlende Escaping-Verdopplung in `Einschätzung && Handlungstipps` korrigiert.

## [1.3.4] - 2026-12-01
### Fixed
- **Diagnose-Dialog → Langzeitstatistik (`src/ui/ping_history_view.py`, `src/ui/ping_history_charts.py`):**
  - `_AdaptiveStackedWidget` berücksichtigt für `sizeHint()`/`minimumSizeHint()` nur die jeweils sichtbare Unterseite, und `PingHistoryGraphWidget` ist auf `220–320 px` Höhe begrenzt — damit strecken viele Einträge in der versteckten *Störungs-Chronik* das Ping-/Jitter-Diagramm unter Linux nicht mehr auf über 1000 px.
  - Toggle-Buttons (*Verlauf & Profil*, Zeitraum-Auswahl, Overlay-Pills) nutzen nun einheitliche Schriftstärke (`font-weight: 600`) und ausreichend horizontales Padding, sodass aktivierte Beschriftungen unter Linux nicht mehr abgeschnitten werden.
- **Linux / KDE Plasma Fensterpositionen (`src/autostart.py`, `src/ui/settings_dlg.py`, `src/ui/health_dialog.py`, `src/ui/widget.py`, `src/ui/widget_window.py`):**
  - Die KWin-Regel `TrafficBox-Position` filtert nun per exaktem Fenstertitel (`titlematch=1`), sodass die erzwungene Hauptwidget-Position nicht mehr versehentlich auf den Einstellungs- und den Diagnose-/Langzeitstatistik-Dialog angewendet wird.
  - Nicht-destruktive `Remember`-Regeln (`positionrule=4`) für `TrafficBox Einstellungen` und `TrafficBox – Internet-Diagnose & Status` in `kwinrulesrc` ergänzt (bereits von KWin gemerkte Dialog-Positionen bleiben erhalten).
  - Post-Map-Geometrie-Wiederherstellung (`showEvent` mit kurzem `QTimer.singleShot`), Schutz vor `hideEvent`-Überschreiben nach dem Schließen sowie Schutz vor `(0, 0)`-Überschreibungen auf nativem Wayland und Unterstützung negativer Multi-Monitor-Koordinaten im Einstellungsdialog ergänzt.

## [1.3.3] - 2026-11-30
### Changed
- **Diagnose-Dialog → Langzeitstatistik (`src/ui/ping_history_charts.py`, `src/ui/ping_history_view.py`):**
  - Kompakte, farbcodierte **Inline-Legende** oben rechts im Ping- und Jitter-Diagramm ergänzt (`Ping`, `Min–p95`-Korridor, `Ø`-Referenzlinie, `LAN`, `DNS`, `Verlust`, `Ø Jitter`).
  - **Farbige Indikatoren** im Hover-Tooltip des Diagramms hinzugefügt, damit jede Kennzahl direkt ihrer Linie zugeordnet werden kann.
  - Overlay-Umschalter (*LAN-Ping*, *DNS-Latenz*) direkt zwischen KPI-Karten und Diagramm platziert.

## [1.3.2] - 2026-11-30
### Changed
- **Interne Modularisierung (Code-Struktur):**
  - `src/ui/settings_dlg.py` in das Paket `src/ui/settings/` (`tabs_general_fritz.py`, `tabs_display_network.py`, `tab_about.py`) mit Tab-Mixins und schlankem `SettingsDialog` aufgeteilt.
  - `src/api/ping_history.py` in Datenmodelle (`src/api/ping_history_models.py`), reine Aggregations-/Statistik- & CSV-Logik (`src/api/ping_history_analytics.py`) und den SQLite-Store (`src/api/ping_history.py`) getrennt.
  - `src/ui/ping_history_view.py` von den beiden `QPainter`-Charts (`src/ui/ping_history_charts.py`) entkoppelt.

## [1.3.1] - 2026-11-30
### Fixed
- **Diagnose-Dialog → Langzeitstatistik (`src/ui/ping_history_view.py`):**
  - Overlay-Umschalter für *LAN-Ping* und *DNS-Latenz* von gestylten Checkboxen auf klar unterscheidbare farbige Legenden-Pills umgestellt.

## [1.3.0] - 2026-11-30
### Added
- **LAN-Ping, DNS-Latenz & Störungs-Chronik in der Langzeitstatistik (`src/api/ping_history.py`, `src/ui/ping_history_view.py`):**
  - Erfasst automatisch **LAN-/Gateway-Ping**, **DNS-Antwortzeit** (inkl. Fehlerzähler) und eine ereignisbasierte **Störungs-Chronik** (`health_events` mit Start-/Endzeit, Dauer, Status-Tag, Ursache und **Verfügbarkeit in %**) in `ping_history.db` (bestehende Datenbanken werden automatisch per `ALTER TABLE` erweitert).
  - Neue Segment-Umschaltung im Tab **„Langzeitstatistik“**: **„Verlauf & Profil“** (mit optionalen Overlays für *LAN-Ping* und *DNS-Latenz*) und **„Störungs-Chronik“** (inkl. *Nur Ausfälle & DNS*-Filter und eigenem *Chronik-CSV*-Export).
### Changed
- **Langzeitstatistik (`src/config.py`, `src/api/ping_history.py`, `src/ui/settings_dlg.py`):**
  - Standard-Aufbewahrungsdauer der Ping- & Jitter-Langzeitstatistik von 2 Jahren (730 Tagen) auf **90 Tage** geändert (weiterhin umstellbar auf 1 Jahr, 2 Jahre oder Unbegrenzt).
### Fixed
- **Diagnose-Dialog → Tab „Langzeitstatistik“ (`src/ui/ping_history_view.py`):**
  - KPI-Karten auf ein **2×2-Raster** umgestellt, Zeitraum-/Aktionsbuttons kompakter formatiert und `wordWrap` für den Datenbank-Pfad im Footer aktiviert, damit bei schmalen Fensterbreiten (480–540 px) nichts mehr rechts abgeschnitten wird.

## [1.2.1] - 2026-11-30
### Fixed
- **Windows-Standalone-Binary (`TrafficBox.spec`):**
  - `sqlite3` und `_sqlite3` aus der PyInstaller-`excludes`-Liste entfernt, damit die gepackte `TrafficBox.exe` ohne `ModuleNotFoundError: No module named 'sqlite3'` startet.

## [1.2.0] - 2026-11-30
### Added
- **Langzeitstatistik für Ping, Jitter & Paketverlust (`src/api/ping_history.py`, `src/ui/ping_history_view.py`):**
  - Lokales, striktes Opt-In-SQLite-Archiv (`ping_history.db` im Konfigurationsordner, wird erst bei Aktivierung angelegt) mit **zweistufiger Speicherung**: 30 Tage im 1-Minuten-Detail, ab Tag 31 automatische Verdichtung auf 1-Stunden-Buckets (Aufbewahrung: 90 Tage / 1 Jahr / 2 Jahre / Unbegrenzt).
  - Separates Erfassen der **Ruhelast-Werte (`< 40 %` Auslastung)** zur sauberen Unterscheidung zwischen Bufferbloat und echten Leitungs-/Provider-Veränderungen; 100-%-Ausfälle werden als `NULL` mit roten Loss-Markern statt falscher `0 ms` gespeichert.
  - Neuer Tab **„Langzeitstatistik“** im Diagnose-Dialog (`InternetHealthDialog`) mit Zeitraum-Auswahl (`6 Std` bis `Gesamt`), `Nur Ruhelast (< 40 %)`-Filter, 4 Trend-KPI-Karten, zweigeteiltem `QPainter`-Verlaufsgraph, `00–23 Uhr`-Tageszeitprofil, CSV-Export und Löschfunktion.
### Changed
- **Einstellungen → Tab „Netzwerk“ (`src/ui/settings_dlg.py`):**
  - Per Segment-Bar übersichtlich in **„PC-Traffic & Diagnose“** und **„Ping & Langzeitstatistik“** aufgeteilt – inklusive direkter Verlinkung in den Statistik-Tab des Diagnose-Dialogs.

## [1.1.3] - 2026-11-30
### Fixed
- **Einstellungen → Tab „Über“:**
  - Redundanten Hinweistext im Bereich *Software-Update* entfernt; das Status-Label wird erst bei einer aktiven Update-Prüfung eingeblendet.

## [1.1.2] - 2026-11-30
### Fixed
- **Windows-Self-Update & Dialog-Lokalisierung:**
  - Austausch der laufenden `TrafficBox.exe` auf ein verstecktes PowerShell-Swap-Skript mit UTF-8-BOM, Warte-Loop auf Kind- **und** PyInstaller-Bootloader-Eltern-PID, Datei-Lock-Retries und Bereinigung von `_PYI_*`/`_MEIPASS`-Umgebungsvariablen umgestellt (verhindert Konsolenflackern, hängende `.new`-Dateien und Neustart-Abstürze).
  - Bestätigungsdialog beim Update auf rein deutsche Buttons (*„Ja, aktualisieren“* / *„Abbrechen“*) umgestellt, Statustext verkürzt und Thread-Shutdown beim Beenden bereinigt.

## [1.1.1] - 2026-11-30
### Fixed
- **Einstellungen → Tab „Allgemein“:**
  - Layout vereinheitlicht: „Programmordner“ sitzt nun als kompakter Button neben „Log-Ordner“ und „Diagnose-Bericht“ in der Gruppe *Diagnose & Ordner*, statt im Autostart-Formular auf die volle Breite gestreckt zu werden.

## [1.1.0] - 2026-11-30
### Added
- **Self-Update-Mechanismus (`src/updater.py` & „Über“-Tab):**
  - Manueller Button **„Nach Updates suchen“** auf der „Über“-Seite (fragt nur auf Klick die GitHub-Releases-API ab) inklusive **„Jetzt aktualisieren & neu starten“**.
  - Lädt unter Windows `TrafficBox.exe` und unter Linux `TrafficBox-linux-src.tar.gz` herunter, verifiziert zwingend die `SHA256SUMS.txt`-Prüfsumme und ersetzt die Dateien mit anschließendem automatischem Neustart (Git-Entwicklerverzeichnisse werden automatisch geschützt).
- **Programmverzeichnis & Windows-Metadaten:**
  - Neuer Button **„Programmverzeichnis öffnen“** im Tab **Allgemein** zum schnellen Öffnen des aktuellen Installationsordners.
  - Eingebettete Windows-Versionsinformationen (`VSVersionInfo`) in `TrafficBox.exe` (sichtbar unter *Eigenschaften → Details*).
  - Release-Workflow (`.github/workflows/release.yml`) erzeugt zusätzlich `TrafficBox-linux-src.tar.gz` inklusive SHA256-Prüfsumme.

## [1.0.1] - 2026-11-29
### Added
- **Internet-Diagnose-Logging (`trafficbox.health`):**
  - Protokolliert Statuswechsel der Internet-Gesundheitsprüfung datenschutzkonform (über `PrivacyRedactionFilter`, ohne private IPs) ins Rotating-Log (`WARNING` bei Störungen, `INFO` bei Erholung, `DEBUG` bei einzelnen Canary-Fehlern).
### Fixed
- **Ping/Jitter-Graph & Internet-Klassifizierung:**
  - Brush-Leak im Ping/Jitter-Graph behoben (`SplitTrafficGraphWidget._draw_ping_jitter_graph`), bei dem einzelne gültige Ping-Punkte zwischen Paketverlusten einen deckenden Cyan-Brush aktiv ließen und nachfolgende Ping-/Jitter-Linien als gefüllte Dreiecke zeichneten.
  - Hoher Ping-Verlust (> 20 %) führt bei funktionierenden HTTPS-Canaries nicht mehr zu einem „Kein Internet“-Fehlalarm (`ZOMBIE_WAN`/`OFFLINE`), sondern wird sauber als `Eingeschränkt` (`DEGRADED` mit Verlust-Prozent) klassifiziert.
  - `_default_resolve_host()` verwirft nicht-global routbare IPs (z. B. `0.0.0.0` / `127.0.0.1` durch DNS-Blocker/Sinkholes), damit stattdessen die Direct-IP-Canaries (`1.1.1.1` / `8.8.8.8`) greifen.
- **Linux / KDE Plasma Taskleisten-Ausblendung:**
  - `sync_kwin_position_rule()` mit exklusivem File-Lock (`fcntl.flock` auf `.kwinrulesrc.lock`) abgesichert und `Order=`/`rules=`-Zusammenführung für Plasma 6 korrigiert, damit parallele Autostarts (z. B. mit `SystemBox`) die KWin-Regel nicht mehr überschreiben.
  - `_apply_x11_skip_taskbar()` nutzt unter X11/XWayland (`xcb`) nun eine EWMH-konforme `_NET_WM_STATE_ADD`-`ClientMessage` via `libX11.so.6` statt `xprop -set`, wodurch `_NET_WM_STATE_SKIP_TASKBAR` / `_NET_WM_STATE_SKIP_PAGER` zuverlässig nach dem Mapping greifen und `_NET_WM_STATE_ABOVE` erhalten bleibt.
  - KWin-Regel wird beim Erststart nun auch für die berechnete Standardposition synchronisiert.

## [1.0.0] - 2026-11-21
### Added
- **Live-Traffic-Monitoring (passwortfrei per UPnP):**
  - Echtzeit-Erfassung von Download- und Upload-Raten an UPnP-fähigen Routern (z. B. AVM FRITZ!Box über Port `49000`) inklusive Leitungskapazität, Auslastungsbalken, rollierendem 60-Sekunden-Peak und umschaltbarer Darstellung (`Byte/s` ↔ `Bit/s`).
  - Eigener Qt6-Oszilloskop-Graph mit Wurzel-, dynamischer und fester Skalierung, interaktivem Hover-HUD, Kompakt-Modus („nur Zahlen“) und Nur-Graph-Modus.
- **Internet-Qualitäts-, Ping-, Jitter- & DNS-Diagnose:**
  - Live-Ping- & Jitter-Graph (native Win32-ICMP-API bzw. unprivilegierte Linux-ICMP-Sockets ohne externe Subprozesse) mit sichtbaren Timeout-/Verlustmarkern.
  - 5-stufige Internet-Erreichbarkeitsprüfung (*Stabil*, *Eingeschränkt*, *DNS-Störung*, *Kein Internet / Verbindung hängt*, *LAN-Problem*) mit Dual-Stack-HTTPS-`204`-Tests, direkter DNS-Prüfung ohne Cache und klickbarem Detail- & Tipps-Fenster.
- **Optionale Zusatzmodule & automatischer Fallback:**
  - Optionaler Fritz!OS-Login für integrierte Online-Zähler (*Heute, Gestern, Woche, Monat, Vormonat*) und Gäste-WLAN-Traffic-Anteil.
  - Lokaler PC-Traffic-Monitor sowie automatischer Fallback auf den lokalen Netzwerkadapter, wenn unterwegs keine FRITZ!Box erreichbar ist.
- **Desktop-Integration, Themes & Bedienung:**
  - Plattformübergreifend für **Windows 10/11** und **Linux / KDE Plasma** (Wayland/XWayland inkl. automatischer Taskleisten-Ausblendung und KWin-Positionsregel).
  - Rahmenloses Widget mit System-Tray-Icon + dynamischer Status-LED, magnetischem Einrasten an Bildschirmrändern (Edge Snapping), HiDPI-UI-Skalierung (`70–300 %`), 5 kuratierten Farb-Themes, modernem Color-Picker, Autostart und optionalem Portabel-Modus (`local/config.json`).
- **Sicherheit, Datenschutz & Diagnose:**
  - 100 % lokale Verarbeitung ohne Telemetrie; optionale externe Diagnose-Checks einzeln abschaltbar.
  - Gehärteter Fritz!OS-Login (PBKDF2-SHA256 Challenge-Response, MD5 standardmäßig blockiert), automatische Heim-Router-Bindung per UDN (fail-closed) und geschützte Passwort-Speicherung (Windows DPAPI bzw. Linux PBKDF2-HMAC + `0600`-Dateirechte).
  - Datensparsames Rotating-File-Logging mit automatischer Maskierung sensibler Daten sowie vorbefülltem, anonymisiertem GitHub-Fehlerbericht im „Über“-Tab.
- **Open-Source-Release, Tests & Automatisierung:**
  - Veröffentlicht unter der **MIT-Lizenz** (`LICENSE`) mit 128 isolierten Unit-Tests.
  - GitHub-Actions-Workflows für automatische Linux-/Windows-Tests (CI) und reproduzierbare Windows-Standalone-Releases (`TrafficBox.exe` + `SHA256SUMS.txt`).
