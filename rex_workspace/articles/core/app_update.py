"""Check, download and safely start official RexArticles Windows updates."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from rex_workspace.articles.core.trigu_api import _build_ssl_context


GITHUB_LATEST_RELEASE_URL = (
    "https://api.github.com/repos/chepuhachepuha/RexArticle/releases/latest"
)
DOWNLOAD_CHUNK_SIZE = 256 * 1024
REQUEST_TIMEOUT_SECONDS = 25
_RELEASE_TAG_PATTERN = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


class UpdateError(RuntimeError):
    """A release cannot be safely checked, downloaded or installed."""


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    version_parts: tuple[int, int, int]
    release_url: str
    installer_url: str
    sha256: str


def parse_release_version(value: str) -> tuple[int, int, int] | None:
    """Parse the project's stable release tag format, ``vX.Y.Z`` only."""
    match = _RELEASE_TAG_PATTERN.fullmatch(str(value or "").strip())
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def parse_installed_version(value: str) -> tuple[int, int, int] | None:
    """Parse an embedded packaged version, accepting an optional ``v``."""
    text = str(value or "").strip()
    if text and not text.startswith("v"):
        text = f"v{text}"
    return parse_release_version(text)


def _read_json_response(response) -> dict:
    try:
        value = json.loads(response.read().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise UpdateError("GitHub вернул некорректные данные о релизе.") from error
    if not isinstance(value, dict):
        raise UpdateError("GitHub вернул некорректные данные о релизе.")
    return value


def fetch_latest_release(
    *,
    opener: Callable = urlopen,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> ReleaseInfo:
    """Return the latest stable release and its matching official installer."""
    request = Request(
        GITHUB_LATEST_RELEASE_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "RexArticles-update-checker",
        },
    )
    try:
        with opener(request, timeout=timeout, context=_build_ssl_context()) as response:
            payload = _read_json_response(response)
    except HTTPError as error:
        if error.code == 404:
            raise UpdateError("Опубликованных версий программы пока нет.") from error
        raise UpdateError(f"GitHub вернул ошибку {error.code}.") from error
    except (URLError, OSError) as error:
        raise UpdateError("Не удалось подключиться к GitHub. Проверьте интернет.") from error

    tag = str(payload.get("tag_name", "")).strip()
    version_parts = parse_release_version(tag)
    if version_parts is None:
        raise UpdateError("Последний GitHub Release имеет неподдерживаемый номер версии.")

    expected_name = f"RexArticles-Setup-{tag}.exe"
    asset = next(
        (
            item for item in payload.get("assets", [])
            if isinstance(item, dict) and item.get("name") == expected_name
        ),
        None,
    )
    if asset is None:
        raise UpdateError("В последнем релизе нет установщика Windows.")

    digest = str(asset.get("digest", "")).strip().casefold()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise UpdateError("GitHub не предоставил контрольную сумму установщика.")
    installer_url = str(asset.get("browser_download_url", "")).strip()
    release_url = str(payload.get("html_url", "")).strip()
    if not installer_url or not release_url:
        raise UpdateError("GitHub не предоставил ссылку на релиз.")

    return ReleaseInfo(
        version=tag[1:],
        version_parts=version_parts,
        release_url=release_url,
        installer_url=installer_url,
        sha256=digest.split(":", 1)[1],
    )


def is_update_available(installed_version: str, release: ReleaseInfo) -> bool:
    """Return whether a stable GitHub release is newer than this application."""
    installed_parts = parse_installed_version(installed_version)
    return installed_parts is not None and release.version_parts > installed_parts


def download_release_installer(
    release: ReleaseInfo,
    destination_dir: str,
    *,
    opener: Callable = urlopen,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
    progress_callback: Callable[[int, int], None] | None = None,
) -> str:
    """Download a release asset atomically and verify its GitHub SHA-256."""
    directory = Path(destination_dir)
    destination = directory / f"RexArticles-Setup-v{release.version}.exe"
    temporary = Path(f"{destination}.part")
    downloaded = 0
    try:
        directory.mkdir(parents=True, exist_ok=True)
        temporary.unlink(missing_ok=True)
        request = Request(
            release.installer_url,
            headers={"User-Agent": "RexArticles-updater"},
        )
        digest = hashlib.sha256()
        with opener(request, timeout=timeout, context=_build_ssl_context()) as response, open(
            temporary, "wb"
        ) as file:
            try:
                total = int(response.headers.get("Content-Length", "0"))
            except (TypeError, ValueError):
                total = 0
            while chunk := response.read(DOWNLOAD_CHUNK_SIZE):
                file.write(chunk)
                digest.update(chunk)
                downloaded += len(chunk)
                if progress_callback:
                    progress_callback(downloaded, total)
        if digest.hexdigest().casefold() != release.sha256.casefold():
            raise UpdateError("Контрольная сумма установщика не совпала. Обновление отменено.")
        os.replace(temporary, destination)
        return str(destination)
    except UpdateError:
        temporary.unlink(missing_ok=True)
        raise
    except (HTTPError, URLError, OSError, ValueError) as error:
        temporary.unlink(missing_ok=True)
        raise UpdateError("Не удалось скачать установщик обновления.") from error


def _powershell_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def start_installer_after_exit(
    installer_path: str,
    application_path: str,
    *,
    parent_pid: int | None = None,
    popen: Callable = subprocess.Popen,
) -> None:
    """Detach a Windows updater that installs after this process has exited."""
    if not sys.platform.startswith("win"):
        raise UpdateError("Автообновление доступно только в Windows-версии.")
    if not os.path.isfile(installer_path):
        raise UpdateError("Не найден скачанный установщик обновления.")
    if not os.path.isfile(application_path):
        raise UpdateError("Не найден установленный файл RexArticles.exe.")

    pid = parent_pid if parent_pid is not None else os.getpid()
    installer = _powershell_literal(os.path.abspath(installer_path))
    application = _powershell_literal(os.path.abspath(application_path))
    command = (
        f"$parent = Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue; "
        "if ($parent) { $parent.WaitForExit() }; "
        f"$setup = Start-Process -FilePath {installer} "
        "-ArgumentList @('/SILENT', '/NORESTART') -Wait -PassThru; "
        f"if ($setup.ExitCode -eq 0) {{ Start-Process -FilePath {application} }}"
    )
    creationflags = (
        getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    try:
        popen(
            [
                "powershell.exe", "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-Command", command,
            ],
            creationflags=creationflags,
            close_fds=True,
        )
    except OSError as error:
        raise UpdateError("Не удалось запустить обновление программы.") from error
