"""Self-update mechanism via GitHub Releases with SHA256 verification."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from typing import Callable
import urllib.error
import urllib.parse
import urllib.request

from src import __version__
from src.config import get_app_dir

GITHUB_OWNER = "WhiteSephi"
GITHUB_REPO = "traffic-box"
GITHUB_API_LATEST_RELEASE = (
    f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
)
WINDOWS_ASSET_NAME = "TrafficBox.exe"
LINUX_ASSET_NAME = "TrafficBox-linux-src.tar.gz"
CHECKSUMS_ASSET_NAME = "SHA256SUMS.txt"
MAX_DOWNLOAD_BYTES = 150 * 1024 * 1024
LINUX_UPDATABLE_ENTRIES = (
    "src",
    "assets",
    "start_linux.sh",
    "requirements.txt",
    "LICENSE",
    "README.md",
    "CHANGELOG.md",
)

_ALLOWED_GITHUB_HOSTS = frozenset(
    {
        "github.com",
        "api.github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)
_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+[*]?(.+)$")


class UpdateError(RuntimeError):
    """Raised when checking, downloading, verifying, or applying an update fails."""


@dataclass(frozen=True)
class UpdateInfo:
    """Metadata describing the latest GitHub release compared to the running version."""

    current_version: str
    latest_version: str
    tag_name: str
    is_update_available: bool
    release_url: str
    release_notes: str
    asset_name: str
    asset_url: str
    checksums_url: str


def parse_version(version_str: str) -> tuple[int, ...]:
    """Parse a semantic version string (with optional leading 'v' and suffix) into ints."""
    cleaned = version_str.strip()
    if cleaned.startswith(("v", "V")):
        cleaned = cleaned[1:]
    cleaned = cleaned.split("+", 1)[0].split("-", 1)[0].strip()
    if not cleaned:
        raise ValueError(f"Ungültige Versionsnummer: {version_str!r}")
    parts = cleaned.split(".")
    parsed: list[int] = []
    for part in parts:
        if not part.isdigit():
            raise ValueError(f"Ungültige Versionsnummer: {version_str!r}")
        parsed.append(int(part))
    return tuple(parsed)


def is_newer_version(latest: str, current: str) -> bool:
    """Return True if *latest* is strictly newer than *current*."""
    latest_parts = parse_version(latest)
    current_parts = parse_version(current)
    max_len = max(len(latest_parts), len(current_parts))
    latest_padded = latest_parts + (0,) * (max_len - len(latest_parts))
    current_padded = current_parts + (0,) * (max_len - len(current_parts))
    return latest_padded > current_padded


def is_safe_github_url(url: str) -> bool:
    """Validate that *url* uses HTTPS and points to a trusted GitHub host."""
    if not url or not isinstance(url, str):
        return False
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower().rstrip(".")
    return host in _ALLOWED_GITHUB_HOSTS or host.endswith(".githubusercontent.com")


def is_git_checkout(app_dir: Path | None = None) -> bool:
    """Return True if the application directory is a Git working tree."""
    target = app_dir if app_dir is not None else get_app_dir()
    return (target / ".git").exists()


def can_self_update(
    app_dir: Path | None = None,
    platform_name: str | None = None,
    is_frozen: bool | None = None,
) -> tuple[bool, str]:
    """Check whether in-place self-updating is supported and permitted in *app_dir*."""
    target = app_dir if app_dir is not None else get_app_dir()
    plat = platform_name if platform_name is not None else sys.platform
    frozen = is_frozen if is_frozen is not None else bool(getattr(sys, "frozen", False))

    if is_git_checkout(target):
        return (
            False,
            "Git-Entwicklerverzeichnis erkannt (.git vorhanden). "
            "Bitte über 'git pull' aktualisieren oder die Standalone-Version "
            "in einen eigenen Programmordner kopieren.",
        )

    if plat == "win32" and not frozen:
        return (
            False,
            "Windows-Self-Update ist nur für die kompilierte TrafficBox.exe verfügbar "
            "(aktuell läuft das Python-Skript).",
        )

    try:
        target.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=target, prefix=".tb_write_test_", delete=True
        ):
            pass
    except OSError:
        hint = (
            r"%LOCALAPPDATA%\Programs\TrafficBox"
            if plat == "win32"
            else "~/.local/share/trafficbox"
        )
        return (
            False,
            f"Keine Schreibrechte im Programmverzeichnis ({target}). "
            f"Empfohlener Speicherort ohne Admin-Rechte: {hint}",
        )

    return True, ""


def _build_request(url: str, accept: str = "application/octet-stream") -> urllib.request.Request:
    if not is_safe_github_url(url):
        raise UpdateError(f"Nicht vertrauenswürdige Update-URL blockiert: {url}")
    return urllib.request.Request(
        url,
        headers={
            "Accept": accept,
            "User-Agent": f"TrafficBox/{__version__}",
        },
        method="GET",
    )


def check_for_update(
    current_version: str = __version__,
    platform_name: str | None = None,
    timeout: float = 10.0,
) -> UpdateInfo:
    """Query the latest GitHub release and compare it with *current_version*."""
    plat = platform_name if platform_name is not None else sys.platform
    expected_asset = WINDOWS_ASSET_NAME if plat == "win32" else LINUX_ASSET_NAME

    req = _build_request(
        GITHUB_API_LATEST_RELEASE,
        accept="application/vnd.github+json",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final_url = resp.geturl()
            if final_url and not is_safe_github_url(final_url):
                raise UpdateError("Weiterleitung auf nicht vertrauenswürdige URL blockiert.")
            raw_data = resp.read(2 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise UpdateError(
                "GitHub-API-Ratenlimit erreicht. Bitte in einigen Minuten erneut versuchen."
            ) from exc
        if exc.code == 404:
            raise UpdateError("Noch kein GitHub-Release gefunden.") from exc
        raise UpdateError(f"GitHub-Abfrage fehlgeschlagen (HTTP {exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError(
            f"Verbindung zu GitHub fehlgeschlagen: {exc}"
        ) from exc

    try:
        payload = json.loads(raw_data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError("Ungültige Antwort von der GitHub-API erhalten.") from exc

    if not isinstance(payload, dict):
        raise UpdateError("Unerwartetes Antwortformat der GitHub-API.")

    tag_name = str(payload.get("tag_name") or "").strip()
    if not tag_name:
        raise UpdateError("Release-Tag fehlt in der GitHub-Antwort.")

    try:
        newer = is_newer_version(tag_name, current_version)
    except ValueError as exc:
        raise UpdateError(f"Ungültiger Release-Tag '{tag_name}': {exc}") from exc

    latest_version = tag_name[1:] if tag_name.startswith(("v", "V")) else tag_name
    release_url = str(payload.get("html_url") or "").strip()
    if release_url and not is_safe_github_url(release_url):
        release_url = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases"
    release_notes = str(payload.get("body") or "").strip()

    asset_url = ""
    checksums_url = ""
    assets = payload.get("assets") or []
    if isinstance(assets, list):
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "").strip()
            url = str(asset.get("browser_download_url") or "").strip()
            if not url or not is_safe_github_url(url):
                continue
            if name == expected_asset:
                asset_url = url
            elif name == CHECKSUMS_ASSET_NAME:
                checksums_url = url

    return UpdateInfo(
        current_version=current_version,
        latest_version=latest_version,
        tag_name=tag_name,
        is_update_available=newer,
        release_url=release_url,
        release_notes=release_notes,
        asset_name=expected_asset,
        asset_url=asset_url,
        checksums_url=checksums_url,
    )


def parse_sha256_sums(content: str) -> dict[str, str]:
    """Parse a SHA256SUMS.txt file into a mapping of basename -> lowercase hex digest."""
    sums: dict[str, str] = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _SHA256_LINE_RE.match(line)
        if not match:
            continue
        digest, filename = match.group(1).lower(), match.group(2).strip()
        basename = Path(filename).name
        if basename:
            sums[basename] = digest
    return sums


def compute_sha256(file_path: Path) -> str:
    """Compute the lowercase SHA256 hex digest of *file_path*."""
    h = hashlib.sha256()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def verify_file_sha256(file_path: Path, expected_hex: str) -> bool:
    """Verify *file_path* against *expected_hex* using constant-time comparison."""
    cleaned = expected_hex.strip().lower()
    if len(cleaned) != 64:
        return False
    actual = compute_sha256(file_path)
    return hmac.compare_digest(actual, cleaned)


def download_file(
    url: str,
    dest_path: Path,
    progress_cb: Callable[[int, int], None] | None = None,
    timeout: float = 30.0,
) -> Path:
    """Download *url* to *dest_path* with GitHub host validation and size limits."""
    req = _build_request(url)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f"{dest_path.name}.part")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final_url = resp.geturl()
            if final_url and not is_safe_github_url(final_url):
                raise UpdateError("Download-Weiterleitung auf unsichere Domain blockiert.")
            header_len = resp.headers.get("Content-Length")
            total_bytes = int(header_len) if header_len and header_len.isdigit() else 0
            if total_bytes > MAX_DOWNLOAD_BYTES:
                raise UpdateError("Update-Datei überschreitet die maximal zulässige Größe.")

            downloaded = 0
            with tmp_path.open("wb") as out_fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > MAX_DOWNLOAD_BYTES:
                        raise UpdateError("Download abgebrochen: Datei zu groß.")
                    out_fh.write(chunk)
                    if progress_cb is not None:
                        progress_cb(downloaded, total_bytes)
        tmp_path.replace(dest_path)
        return dest_path
    except UpdateError:
        tmp_path.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        tmp_path.unlink(missing_ok=True)
        raise UpdateError(f"Download fehlgeschlagen: {exc}") from exc


def _clean_subprocess_env() -> dict[str, str]:
    """Return a clean copy of os.environ without PyInstaller onefile bootloader vars."""
    return {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("_PYI_", "_MEIPASS", "PYINSTALLER_"))
    }


def prepare_and_apply_windows_update(
    downloaded_exe: Path,
    target_exe: Path,
    pid: int | None = None,
    parent_pid: int | None = None,
    spawn: bool = True,
) -> Path:
    """Stage *downloaded_exe* as .new and spawn a hidden PowerShell helper to swap & restart."""
    if not downloaded_exe.is_file():
        raise UpdateError("Heruntergeladene Update-Datei wurde nicht gefunden.")

    current_pid = pid if pid is not None else os.getpid()
    pids_to_wait: list[int] = [current_pid]
    ppid = parent_pid
    if ppid is None and pid is None and getattr(sys, "frozen", False):
        ppid = os.getppid()
    if ppid is not None and ppid > 0 and ppid != current_pid:
        pids_to_wait.append(ppid)

    staged_new = target_exe.with_name(f"{target_exe.name}.new")
    backup_exe = target_exe.with_name(f"{target_exe.name}.bak")
    shutil.copy2(downloaded_exe, staged_new)

    script_path = Path(tempfile.gettempdir()) / f"trafficbox_update_{current_pid}.ps1"

    def _ps_quote(val: Path | str) -> str:
        return "'" + str(val).replace("'", "''") + "'"

    pids_literal = ", ".join(str(p) for p in pids_to_wait)
    script_content = (
        "$ErrorActionPreference = 'SilentlyContinue'\n"
        f"$target = {_ps_quote(target_exe)}\n"
        f"$new = {_ps_quote(staged_new)}\n"
        f"$bak = {_ps_quote(backup_exe)}\n"
        f"$workDir = {_ps_quote(target_exe.parent)}\n"
        f"$pids = @({pids_literal})\n"
        "\n"
        "# Wait until both the Python child and PyInstaller bootloader parent have exited\n"
        "for ($i = 0; $i -lt 40; $i++) {\n"
        "    $alive = $false\n"
        "    foreach ($p in $pids) {\n"
        "        if (Get-Process -Id $p -ErrorAction SilentlyContinue) { $alive = $true; break }\n"
        "    }\n"
        "    if (-not $alive) { break }\n"
        "    Start-Sleep -Milliseconds 250\n"
        "}\n"
        "\n"
        "$replaced = $false\n"
        "for ($r = 0; $r -lt 30; $r++) {\n"
        "    try {\n"
        "        if (Test-Path -LiteralPath $bak) { Remove-Item -LiteralPath $bak -Force -ErrorAction Stop }\n"
        "        if (Test-Path -LiteralPath $target) { Move-Item -LiteralPath $target -Destination $bak -Force -ErrorAction Stop }\n"
        "        Move-Item -LiteralPath $new -Destination $target -Force -ErrorAction Stop\n"
        "        $replaced = $true\n"
        "        break\n"
        "    } catch {\n"
        "        if ((-not (Test-Path -LiteralPath $target)) -and (Test-Path -LiteralPath $bak)) {\n"
        "            Move-Item -LiteralPath $bak -Destination $target -Force -ErrorAction SilentlyContinue\n"
        "        }\n"
        "        Start-Sleep -Milliseconds 300\n"
        "    }\n"
        "}\n"
        "\n"
        "if ($replaced) {\n"
        "    if (Test-Path -LiteralPath $bak) { Remove-Item -LiteralPath $bak -Force -ErrorAction SilentlyContinue }\n"
        "    Start-Process -FilePath $target -WorkingDirectory $workDir\n"
        "}\n"
        "\n"
        "Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue\n"
    )
    script_path.write_text(script_content, encoding="utf-8-sig")

    if spawn:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
            ],
            creationflags=creation_flags,
            env=_clean_subprocess_env(),
            close_fds=True,
        )

    return script_path


def _safe_extract_tar_gz(archive_path: Path, extract_dir: Path) -> Path:
    """Safely extract a .tar.gz archive, blocking path traversal and symlinks."""
    extract_root = extract_dir.resolve()
    extract_root.mkdir(parents=True, exist_ok=True)

    with tarfile.open(archive_path, "r:gz") as tf:
        members = tf.getmembers()
        safe_members: list[tarfile.TarInfo] = []
        for member in members:
            if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                raise UpdateError(f"Unsicherer Archiv-Eintrag blockiert: {member.name}")
            if not (member.isdir() or member.isreg()):
                raise UpdateError(f"Nicht unterstützter Archiv-Eintrag: {member.name}")

            member_path = Path(member.name)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise UpdateError(f"Ungültiger Archiv-Pfad blockiert: {member.name}")

            dest_path = (extract_root / member_path).resolve()
            if dest_path != extract_root and extract_root not in dest_path.parents:
                raise UpdateError(f"Pfad-Ausbruch aus Archiv blockiert: {member.name}")
            safe_members.append(member)

        for member in safe_members:
            dest_path = (extract_root / member.name).resolve()
            if member.isdir():
                dest_path.mkdir(parents=True, exist_ok=True)
            else:
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise UpdateError(f"Konnte Archiv-Datei nicht lesen: {member.name}")
                with extracted, dest_path.open("wb") as out_fh:
                    shutil.copyfileobj(extracted, out_fh)

    if (extract_root / "src").is_dir():
        return extract_root

    subdirs = [p for p in extract_root.iterdir() if p.is_dir()]
    if len(subdirs) == 1 and (subdirs[0] / "src").is_dir():
        return subdirs[0]

    return extract_root


def apply_linux_update(
    archive_path: Path,
    app_dir: Path,
    launch_after: bool = True,
) -> None:
    """Extract *archive_path* safely and replace managed files inside *app_dir*."""
    with tempfile.TemporaryDirectory(prefix="trafficbox_upd_") as tmp_dir:
        source_root = _safe_extract_tar_gz(archive_path, Path(tmp_dir) / "extracted")
        if not (source_root / "src" / "__init__.py").is_file():
            raise UpdateError("Update-Archiv enthält keine gültige TrafficBox-Struktur.")

        for entry_name in LINUX_UPDATABLE_ENTRIES:
            src_entry = source_root / entry_name
            if not src_entry.exists():
                continue
            dst_entry = app_dir / entry_name
            if src_entry.is_dir():
                if dst_entry.exists():
                    shutil.rmtree(dst_entry)
                shutil.copytree(src_entry, dst_entry)
            else:
                shutil.copy2(src_entry, dst_entry)

        start_sh = app_dir / "start_linux.sh"
        if start_sh.is_file():
            try:
                os.chmod(start_sh, 0o755)
            except OSError:
                pass

    if launch_after:
        start_sh = app_dir / "start_linux.sh"
        cmd = [str(start_sh)] if start_sh.is_file() else [sys.executable, "-m", "src.main"]
        subprocess.Popen(
            cmd,
            cwd=str(app_dir),
            env=_clean_subprocess_env(),
            start_new_session=True,
            close_fds=True,
        )


def perform_update(
    info: UpdateInfo,
    progress_cb: Callable[[str, int, int], None] | None = None,
    app_dir: Path | None = None,
) -> None:
    """Download, verify SHA256, and apply the update described by *info*."""
    target_dir = app_dir if app_dir is not None else get_app_dir()
    allowed, reason = can_self_update(target_dir)
    if not allowed:
        raise UpdateError(reason)

    if not info.asset_url:
        raise UpdateError(
            f"Im Release {info.tag_name} wurde kein Paket '{info.asset_name}' gefunden."
        )
    if not info.checksums_url:
        raise UpdateError(
            f"Im Release {info.tag_name} fehlt {CHECKSUMS_ASSET_NAME} zur Sicherheitsprüfung."
        )

    def _emit(stage: str, done: int = 0, total: int = 0) -> None:
        if progress_cb is not None:
            progress_cb(stage, done, total)

    with tempfile.TemporaryDirectory(prefix="trafficbox_dl_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        checksums_path = tmp_root / CHECKSUMS_ASSET_NAME
        _emit("checksums", 0, 0)
        download_file(info.checksums_url, checksums_path)

        sums = parse_sha256_sums(checksums_path.read_text(encoding="utf-8", errors="replace"))
        expected_hash = sums.get(info.asset_name)
        if not expected_hash:
            raise UpdateError(
                f"Keine SHA256-Prüfsumme für '{info.asset_name}' in {CHECKSUMS_ASSET_NAME} gefunden."
            )

        asset_path = tmp_root / info.asset_name
        _emit("download", 0, 0)
        download_file(
            info.asset_url,
            asset_path,
            progress_cb=lambda done, total: _emit("download", done, total),
        )

        _emit("verify", 0, 0)
        if not verify_file_sha256(asset_path, expected_hash):
            raise UpdateError(
                "SHA256-Prüfsumme stimmt nicht überein! Update wurde aus Sicherheitsgründen abgebrochen."
            )

        _emit("apply", 0, 0)
        if sys.platform == "win32":
            target_exe = Path(sys.executable).resolve()
            prepare_and_apply_windows_update(asset_path, target_exe, spawn=True)
        else:
            apply_linux_update(asset_path, target_dir, launch_after=True)
