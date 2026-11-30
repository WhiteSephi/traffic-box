"""Unit tests for src/updater.py."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import urllib.error

from src.updater import (
    CHECKSUMS_ASSET_NAME,
    LINUX_ASSET_NAME,
    WINDOWS_ASSET_NAME,
    UpdateError,
    UpdateInfo,
    _clean_subprocess_env,
    _safe_extract_tar_gz,
    apply_linux_update,
    can_self_update,
    check_for_update,
    is_newer_version,
    is_safe_github_url,
    parse_sha256_sums,
    parse_version,
    perform_update,
    prepare_and_apply_windows_update,
    verify_file_sha256,
)


class TestVersionParsing(unittest.TestCase):
    def test_parse_version_variants(self) -> None:
        self.assertEqual(parse_version("1.0.1"), (1, 0, 1))
        self.assertEqual(parse_version("v1.2.3"), (1, 2, 3))
        self.assertEqual(parse_version("V2.0"), (2, 0))
        self.assertEqual(parse_version("v1.2.3-rc1+build5"), (1, 2, 3))
        with self.assertRaises(ValueError):
            parse_version("")
        with self.assertRaises(ValueError):
            parse_version("v1.a.0")

    def test_is_newer_version(self) -> None:
        self.assertTrue(is_newer_version("v1.1.0", "1.0.1"))
        self.assertTrue(is_newer_version("1.2", "1.1.9"))
        self.assertFalse(is_newer_version("v1.0.1", "1.0.1"))
        self.assertFalse(is_newer_version("v1.0.0", "1.0.1"))


class TestGitHubUrlValidation(unittest.TestCase):
    def test_safe_github_urls(self) -> None:
        self.assertTrue(is_safe_github_url("https://api.github.com/repos/WhiteSephi/traffic-box/releases/latest"))
        self.assertTrue(is_safe_github_url("https://github.com/WhiteSephi/traffic-box/releases/download/v1.1.0/TrafficBox.exe"))
        self.assertTrue(is_safe_github_url("https://objects.githubusercontent.com/github-production-release-asset/123"))
        self.assertTrue(is_safe_github_url("https://release-assets.githubusercontent.com/some-file"))

        self.assertFalse(is_safe_github_url("http://github.com/WhiteSephi/traffic-box"))
        self.assertFalse(is_safe_github_url("https://evil-github.com/TrafficBox.exe"))
        self.assertFalse(is_safe_github_url("https://github.com.attacker.tld/file"))
        self.assertFalse(is_safe_github_url("file:///C:/TrafficBox.exe"))
        self.assertFalse(is_safe_github_url(""))


class TestSha256Verification(unittest.TestCase):
    def test_parse_sha256_sums_and_verify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sample_file = Path(tmp) / "TrafficBox.exe"
            payload = b"trafficbox-binary-payload"
            sample_file.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()

            sums_text = (
                f"{digest}  dist/TrafficBox.exe\n"
                f"{'0' * 64} *TrafficBox-linux-src.tar.gz\n"
                "invalid-line\n"
            )
            parsed = parse_sha256_sums(sums_text)
            self.assertEqual(parsed["TrafficBox.exe"], digest)
            self.assertEqual(parsed["TrafficBox-linux-src.tar.gz"], "0" * 64)

            self.assertTrue(verify_file_sha256(sample_file, digest.upper()))
            self.assertFalse(verify_file_sha256(sample_file, "f" * 64))
            self.assertFalse(verify_file_sha256(sample_file, "short"))


class TestCanSelfUpdate(unittest.TestCase):
    def test_blocks_git_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            allowed, reason = can_self_update(app_dir=root, platform_name="win32", is_frozen=True)
            self.assertFalse(allowed)
            self.assertIn(".git", reason)

    def test_blocks_unfrozen_windows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            allowed, reason = can_self_update(app_dir=Path(tmp), platform_name="win32", is_frozen=False)
            self.assertFalse(allowed)
            self.assertIn("TrafficBox.exe", reason)

    def test_allows_writable_standalone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            allowed_win, _ = can_self_update(app_dir=Path(tmp), platform_name="win32", is_frozen=True)
            allowed_lin, _ = can_self_update(app_dir=Path(tmp), platform_name="linux", is_frozen=False)
            self.assertTrue(allowed_win)
            self.assertTrue(allowed_lin)


class TestCheckForUpdate(unittest.TestCase):
    def _mock_response(self, payload: dict) -> MagicMock:
        resp = MagicMock()
        resp.geturl.return_value = "https://api.github.com/repos/WhiteSephi/traffic-box/releases/latest"
        resp.read.return_value = json.dumps(payload).encode("utf-8")
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        return resp

    def test_check_for_update_windows_and_linux(self) -> None:
        release_payload = {
            "tag_name": "v1.2.0",
            "html_url": "https://github.com/WhiteSephi/traffic-box/releases/tag/v1.2.0",
            "body": "Release notes",
            "assets": [
                {
                    "name": WINDOWS_ASSET_NAME,
                    "browser_download_url": "https://github.com/WhiteSephi/traffic-box/releases/download/v1.2.0/TrafficBox.exe",
                },
                {
                    "name": LINUX_ASSET_NAME,
                    "browser_download_url": "https://github.com/WhiteSephi/traffic-box/releases/download/v1.2.0/TrafficBox-linux-src.tar.gz",
                },
                {
                    "name": CHECKSUMS_ASSET_NAME,
                    "browser_download_url": "https://github.com/WhiteSephi/traffic-box/releases/download/v1.2.0/SHA256SUMS.txt",
                },
            ],
        }
        with patch("urllib.request.urlopen", return_value=self._mock_response(release_payload)):
            win_info = check_for_update("1.1.0", platform_name="win32")
            self.assertTrue(win_info.is_update_available)
            self.assertEqual(win_info.latest_version, "1.2.0")
            self.assertEqual(win_info.asset_name, WINDOWS_ASSET_NAME)
            self.assertTrue(win_info.asset_url.endswith(WINDOWS_ASSET_NAME))

            lin_info = check_for_update("1.2.0", platform_name="linux")
            self.assertFalse(lin_info.is_update_available)
            self.assertEqual(lin_info.asset_name, LINUX_ASSET_NAME)
            self.assertTrue(lin_info.asset_url.endswith(LINUX_ASSET_NAME))

    def test_check_for_update_rate_limit(self) -> None:
        http_err = urllib.error.HTTPError(
            url="https://api.github.com/repos/WhiteSephi/traffic-box/releases/latest",
            code=403,
            msg="Forbidden",
            hdrs=None,  # type: ignore[arg-type]
            fp=None,
        )
        with patch("urllib.request.urlopen", side_effect=http_err):
            with self.assertRaises(UpdateError) as ctx:
                check_for_update("1.0.0")
            self.assertIn("Ratenlimit", str(ctx.exception))


class TestApplyUpdates(unittest.TestCase):
    def _create_tar_gz(self, dest: Path, entries: dict[str, bytes], symlink_name: str | None = None) -> None:
        with tarfile.open(dest, "w:gz") as tf:
            for rel_path, content in entries.items():
                ti = tarfile.TarInfo(name=rel_path)
                ti.size = len(content)
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(content))
            if symlink_name:
                sym = tarfile.TarInfo(name=symlink_name)
                sym.type = tarfile.SYMTYPE
                sym.linkname = "/etc/passwd"
                tf.addfile(sym)

    def test_safe_extract_blocks_traversal_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_trav = root / "trav.tar.gz"
            self._create_tar_gz(bad_trav, {"../evil.txt": b"boom"})
            with self.assertRaises(UpdateError):
                _safe_extract_tar_gz(bad_trav, root / "out1")

            bad_sym = root / "sym.tar.gz"
            self._create_tar_gz(bad_sym, {"src/__init__.py": b"__version__='1.1.0'"}, symlink_name="src/link")
            with self.assertRaises(UpdateError):
                _safe_extract_tar_gz(bad_sym, root / "out2")

    def test_apply_linux_update_preserves_venv_and_local(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / "app"
            (app_dir / "src").mkdir(parents=True)
            (app_dir / "src" / "__init__.py").write_text('__version__ = "1.0.0"\n', encoding="utf-8")
            (app_dir / "src" / "old_file.py").write_text("# old\n", encoding="utf-8")
            (app_dir / ".venv" / "bin").mkdir(parents=True)
            (app_dir / ".venv" / "bin" / "python").write_text("venv", encoding="utf-8")
            (app_dir / "local").mkdir()
            (app_dir / "local" / "config.json").write_text("{}", encoding="utf-8")

            archive = root / LINUX_ASSET_NAME
            self._create_tar_gz(
                archive,
                {
                    "src/__init__.py": b'__version__ = "1.1.0"\n',
                    "start_linux.sh": b"#!/usr/bin/env bash\necho ok\n",
                },
            )

            apply_linux_update(archive, app_dir, launch_after=False)

            self.assertIn("1.1.0", (app_dir / "src" / "__init__.py").read_text(encoding="utf-8"))
            self.assertFalse((app_dir / "src" / "old_file.py").exists())
            self.assertTrue((app_dir / ".venv" / "bin" / "python").is_file())
            self.assertTrue((app_dir / "local" / "config.json").is_file())
            self.assertTrue((app_dir / "start_linux.sh").is_file())
            if os.name != "nt":
                mode = (app_dir / "start_linux.sh").stat().st_mode
                self.assertTrue(bool(mode & stat.S_IXUSR))

    def test_clean_subprocess_env_strips_pyinstaller_vars(self) -> None:
        with patch.dict(
            os.environ,
            {
                "_PYI_ARCHIVE_FILE": "C:/temp/TrafficBox.exe",
                "_MEIPASS2": "C:/temp/_MEI123",
                "PYINSTALLER_RESET_ENVIRONMENT": "1",
                "NORMAL_TEST_VAR": "keep-me",
            },
        ):
            cleaned = _clean_subprocess_env()
            self.assertNotIn("_PYI_ARCHIVE_FILE", cleaned)
            self.assertNotIn("_MEIPASS2", cleaned)
            self.assertNotIn("PYINSTALLER_RESET_ENVIRONMENT", cleaned)
            self.assertEqual(cleaned.get("NORMAL_TEST_VAR"), "keep-me")

    def test_prepare_windows_update_creates_new_and_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dl_exe = root / "dl.exe"
            dl_exe.write_bytes(b"new-exe")
            target_exe = root / "TrafficBox.exe"
            target_exe.write_bytes(b"old-exe")

            script_path = prepare_and_apply_windows_update(
                dl_exe, target_exe, pid=999999, parent_pid=888888, spawn=False
            )
            try:
                self.assertEqual(script_path.suffix, ".ps1")
                self.assertTrue(target_exe.with_name("TrafficBox.exe.new").is_file())
                self.assertTrue(script_path.is_file())
                raw_bytes = script_path.read_bytes()
                self.assertTrue(raw_bytes.startswith(b"\xef\xbb\xbf"))
                script_text = script_path.read_text(encoding="utf-8-sig")
                self.assertIn("TrafficBox.exe.new", script_text)
                self.assertIn("999999", script_text)
                self.assertIn("888888", script_text)
                self.assertIn("Start-Process", script_text)
            finally:
                script_path.unlink(missing_ok=True)

    def test_perform_update_fails_closed_on_hash_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            info = UpdateInfo(
                current_version="1.0.0",
                latest_version="1.1.0",
                tag_name="v1.1.0",
                is_update_available=True,
                release_url="https://github.com/WhiteSephi/traffic-box/releases/tag/v1.1.0",
                release_notes="",
                asset_name=WINDOWS_ASSET_NAME if sys.platform == "win32" else LINUX_ASSET_NAME,
                asset_url="https://github.com/WhiteSephi/traffic-box/releases/download/v1.1.0/TrafficBox.exe",
                checksums_url="https://github.com/WhiteSephi/traffic-box/releases/download/v1.1.0/SHA256SUMS.txt",
            )

            def _fake_download(url: str, dest: Path, progress_cb=None, timeout=30.0) -> Path:
                if dest.name == CHECKSUMS_ASSET_NAME:
                    dest.write_text(f"{'a' * 64}  {info.asset_name}\n", encoding="utf-8")
                else:
                    dest.write_bytes(b"tampered-content")
                return dest

            with patch("src.updater.can_self_update", return_value=(True, "")):
                with patch("src.updater.download_file", side_effect=_fake_download):
                    with self.assertRaises(UpdateError) as ctx:
                        perform_update(info, app_dir=app_dir)
                    self.assertIn("SHA256", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
