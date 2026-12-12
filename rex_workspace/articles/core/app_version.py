"""Application-version helpers shared by the UI and update service."""
from __future__ import annotations

from rex_workspace.articles.core.paths import resource_path


DEVELOPMENT_VERSION = "0.0.0-dev"


def get_app_version() -> str:
    """Return the version embedded into a packaged application.

    Source checkouts intentionally carry the development value.  The release
    workflow replaces the bundled file with the Git tag before PyInstaller
    collects it.
    """
    try:
        with open(resource_path("app_version.txt"), encoding="utf-8") as file:
            value = file.read().strip()
    except OSError:
        return DEVELOPMENT_VERSION
    return value or DEVELOPMENT_VERSION


def is_development_version(version: str | None = None) -> bool:
    """Whether a version cannot safely be compared to published releases."""
    return "dev" in (version or get_app_version()).casefold()
