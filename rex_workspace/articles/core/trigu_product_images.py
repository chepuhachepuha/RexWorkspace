"""Optional on-disk archive for product images returned by Trigu."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from PySide6.QtCore import QEventLoop, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from rex_workspace.articles.core.json_storage import atomic_write_json
from rex_workspace.articles.core.paths import get_data_dir, get_data_path
from rex_workspace.articles.core.trigu_api import _build_ssl_context


ENABLED_CONFIG_KEY = "trigu_download_product_images"
STORES_CONFIG_KEY = "trigu_product_image_stores"
ROOT_FOLDER_NAME = "Trigu изображения"
MAX_IMAGE_BYTES = 15 * 1024 * 1024
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


@dataclass(frozen=True)
class ImageDownloadResult:
    downloaded: int = 0
    skipped: int = 0
    failed: int = 0


def _read_config() -> dict:
    try:
        import json
        with open(get_data_path("config.json"), encoding="utf-8") as file:
            config = json.load(file)
    except (OSError, ValueError):
        return {}
    return config if isinstance(config, dict) else {}


def load_product_image_preferences() -> tuple[bool, set[str]]:
    config = _read_config()
    stores = config.get(STORES_CONFIG_KEY, [])
    return bool(config.get(ENABLED_CONFIG_KEY, False)), {
        str(store).strip() for store in stores if str(store).strip()
    } if isinstance(stores, list) else set()


def save_product_image_preferences(*, enabled=None, stores=None) -> None:
    config = _read_config()
    if enabled is not None:
        config[ENABLED_CONFIG_KEY] = bool(enabled)
    if stores is not None:
        config[STORES_CONFIG_KEY] = sorted({
            str(store).strip() for store in stores if str(store).strip()
        }, key=str.casefold)
    atomic_write_json(get_data_path("config.json"), config)


def should_download_product_images(store_name: str) -> bool:
    enabled, stores = load_product_image_preferences()
    return enabled and str(store_name or "").strip() in stores


def product_images_root() -> str:
    return os.path.join(get_data_dir(), ROOT_FOLDER_NAME)


def _safe_component(value, fallback, max_length=100) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(value or "").strip())
    value = value.strip(" .")
    return (value or fallback)[:max_length]


def _image_path(store_name, marketplace, supply, article, photo_url) -> str:
    """Return a stable article path inside its store, not its supply."""
    destination = os.path.join(
        product_images_root(),
        _safe_component(store_name, "UNKNOWN"),
    )
    article_name = _safe_component(article, "без_артикула", 160)
    extension = os.path.splitext(urlsplit(photo_url).path)[1].casefold()
    if extension not in ALLOWED_EXTENSIONS:
        extension = ".jpg"
    return os.path.join(destination, article_name + extension)


def _article_exists(directory: str, article: str) -> bool:
    prefix = _safe_component(article, "без_артикула", 160) + "."
    try:
        names = os.listdir(directory)
    except OSError:
        return False
    return any(
        name.startswith(prefix) and os.path.getsize(os.path.join(directory, name)) > 0
        for name in names
    )


def _download_image_with_system_ssl(photo_url: str) -> bytes:
    """Use Qt's macOS trust store when Python cannot verify a CDN certificate."""
    manager = QNetworkAccessManager()
    request = QNetworkRequest(QUrl(photo_url))
    request.setRawHeader(b"Accept", b"image/*")
    reply = manager.get(request)
    loop = QEventLoop()
    reply.finished.connect(loop.quit)
    loop.exec()
    try:
        if reply.error() != QNetworkReply.NetworkError.NoError:
            raise OSError(reply.errorString())
        return bytes(reply.readAll())
    finally:
        reply.deleteLater()
        manager.deleteLater()


def _download_image_bytes(photo_url: str, context) -> bytes:
    request = Request(photo_url, headers={
        "Accept": "image/*", "User-Agent": "RexArticles/1.0",
    })
    try:
        with urlopen(request, timeout=25, context=context) as response:
            return response.read(MAX_IMAGE_BYTES + 1)
    except OSError:
        # Python's bundled CA list can miss the trust certificate installed on
        # the Mac, while Qt uses the same native network stack as the preview.
        return _download_image_with_system_ssl(photo_url)


def download_supply_product_images(supply, store_name: str, marketplace: str, items) -> ImageDownloadResult:
    """Download one image per article without sending the Trigu key to CDNs."""
    downloaded = skipped = failed = 0
    seen_articles = set()
    # The Trigu API itself uses this CA-bundle-aware context.  The image CDN
    # must use the same context in a frozen macOS app, where the system bundle
    # is not reliably available to Python.
    context = _build_ssl_context()
    for item in items:
        article = str(item.get("article", "") or "").strip()
        article_key = article.casefold()
        photo_url = str(item.get("photo_big", "") or item.get("photo_min", "")).strip()
        if (
            not photo_url
            or urlsplit(photo_url).scheme not in {"http", "https"}
            or article_key in seen_articles
        ):
            skipped += 1
            continue
        seen_articles.add(article_key)
        path = _image_path(store_name, marketplace, supply, article, photo_url)
        directory = os.path.dirname(path)
        if _article_exists(directory, article):
            skipped += 1
            continue
        try:
            os.makedirs(directory, exist_ok=True)
            content = _download_image_bytes(photo_url, context)
            if not content:
                raise OSError("сервер вернул пустое изображение")
            if len(content) > MAX_IMAGE_BYTES:
                raise OSError("изображение превышает 15 МБ")
            temporary = path + ".tmp"
            with open(temporary, "wb") as file:
                file.write(content)
            os.replace(temporary, path)
            downloaded += 1
        except (OSError, ValueError) as error:
            print(f"[TRIGU] Не удалось скачать фото {article or 'без артикула'}: {error}")
            failed += 1
            try:
                os.unlink(path + ".tmp")
            except OSError:
                pass
    return ImageDownloadResult(downloaded, skipped, failed)
