import os
import yaml
import re
from rex_workspace.articles.manual_overrides import get_override
from rex_workspace.articles.indexer import get_index_for_store
from rex_workspace.articles.core.paths import get_data_path
from rex_workspace.articles.core.text_normalization import normalize_article
from rex_workspace.articles.core.store_manager import KRISTABELL_SIZE_RANGES

CONFIG_PATH = get_data_path("config_matcher.yaml")
_config_cache = None


def load_matcher_config():
    global _config_cache
    if _config_cache is not None:
        return _config_cache

    if not os.path.exists(CONFIG_PATH):
        default_config = {
            "matcher_map": {},
            "default_matcher": "Simple"
        }
        with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
            yaml.dump(default_config, f, ensure_ascii=False, default_flow_style=False)
        _config_cache = default_config
        return _config_cache

    with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
        _config_cache = yaml.safe_load(f)
    return _config_cache


class BaseMatcher:
    """Базовый класс для всех matcher'ов."""

    def find_file_by_article_and_size(self, article, size_from_pdf, store_name, allowed_extensions=None, size_ranges=None, index=None, include_override=True):
        raise NotImplementedError("Subclasses must implement find_file_by_article_and_size")

    def find_file_by_article(self, article, store_name):
        index = get_index_for_store(store_name)
        article = normalize_article(article)
        return self._lookup(index, article)

    @staticmethod
    def _lookup(index, key):
        if key in index:
            return index[key]
        for stored_key, paths in index.items():
            if normalize_article(stored_key) == key:
                return paths
        return []

    def _check_manual_override(self, article, size_from_pdf, store_name):
        if "_" in store_name:
            parts = store_name.rsplit("_", 1)
            if len(parts) == 2:
                actual_store, supply_type = parts
                override_path = get_override(actual_store, supply_type, article, size_from_pdf)
                if override_path and os.path.exists(override_path):
                    return override_path
        return None

    def article_candidates(self, article):
        return [normalize_article(article)]

    def filter_matches(self, matches):
        return matches

    @staticmethod
    def _filter_extensions(matches, allowed_extensions):
        if allowed_extensions is None:
            return matches
        normalised_extensions = {
            extension.lower() if extension.startswith(".") else f".{extension.lower()}"
            for extension in allowed_extensions
        }
        return [
            path for path in matches
            if os.path.splitext(path)[1].lower() in normalised_extensions
        ]

    def _find_range_matches(
        self, article, size_from_pdf, store_name, size_ranges, allowed_extensions,
        index=None,
    ):
        index = get_index_for_store(store_name) if index is None else index
        wanted_size = normalize_article(size_from_pdf)
        candidates = self.article_candidates(article)
        for item in size_ranges or []:
            if not isinstance(item, dict):
                continue
            sizes = {normalize_article(value) for value in item.get("sizes", [])}
            pattern = item.get("pattern", "")
            if not pattern or wanted_size not in sizes:
                continue
            for candidate in candidates:
                key = normalize_article(f"{candidate}{pattern}")
                matches = self._filter_extensions(
                    self.filter_matches(self._lookup(index, key)),
                    allowed_extensions,
                )
                if matches:
                    return matches
        return []

    def find_with_override(
        self, article, size_from_pdf, store_name, search_func,
        allowed_extensions=None, size_ranges=None, index=None,
        include_override=True,
    ):
        raw_article = article
        matches = self._find_range_matches(
            raw_article, size_from_pdf, store_name, size_ranges,
            allowed_extensions, index,
        )
        if not matches:
            article = normalize_article(raw_article)
            matches = search_func(article, size_from_pdf, store_name, index)
        matches = self._filter_extensions(matches, allowed_extensions)
        if matches:
            return matches

        override_path = (
            self._check_manual_override(raw_article, size_from_pdf, store_name)
            if include_override else None
        )
        if override_path:
            return [override_path]
        return []


class SimpleMatcher(BaseMatcher):
    """
    Matcher по умолчанию. Ищет по точному совпадению артикула.
    Исключает .jpg файлы — ищет во всех остальных форматах.
    """

    # Расширения, которые исключаем из поиска
    EXCLUDED_EXTENSIONS = {'.jpg'}

    def filter_matches(self, matches):
        return [path for path in matches if not path.lower().endswith(tuple(self.EXCLUDED_EXTENSIONS))]

    def find_file_by_article_and_size(self, article, size_from_pdf, store_name, allowed_extensions=None, size_ranges=None, index=None, include_override=True):
        def search_func(art, size, store, supplied_index):
            index = get_index_for_store(store) if supplied_index is None else supplied_index
            if self._lookup(index, art):
                # Фильтруем файлы, исключая .jpg
                return self.filter_matches(self._lookup(index, art))
            return []

        return self.find_with_override(
            article, size_from_pdf, store_name, search_func,
            allowed_extensions=allowed_extensions, size_ranges=size_ranges,
            index=index, include_override=include_override,
        )


class RozenbergMatcher(BaseMatcher):
    def article_candidates(self, article):
        return [normalize_article(article).split('-', 1)[0]]

    def find_file_by_article_and_size(self, article, size_from_pdf, store_name, allowed_extensions=None, size_ranges=None, index=None, include_override=True):
        def search_func(art, size, store, supplied_index):
            index = get_index_for_store(store) if supplied_index is None else supplied_index
            clean_article = art.split('-', 1)[0]
            return self._lookup(index, clean_article)

        return self.find_with_override(
            article, size_from_pdf, store_name, search_func,
            allowed_extensions=allowed_extensions, size_ranges=size_ranges,
            index=index, include_override=include_override,
        )


class AlekseevMatcher(BaseMatcher):
    def article_candidates(self, article):
        normalised = normalize_article(article)
        stripped = re.sub(r'(black|white)$', '', normalised)
        return list(dict.fromkeys((normalised, stripped)))

    def find_file_by_article_and_size(self, article, size_from_pdf, store_name, allowed_extensions=None, size_ranges=None, index=None, include_override=True):
        def search_func(art, size, store, supplied_index):
            index = get_index_for_store(store) if supplied_index is None else supplied_index
            matches = self._lookup(index, art)
            if matches:
                return matches

            clean_article = re.sub(r'(black|white)$', '', art)
            return self._lookup(index, clean_article)

        return self.find_with_override(
            article, size_from_pdf, store_name, search_func,
            allowed_extensions=allowed_extensions, size_ranges=size_ranges,
            index=index, include_override=include_override,
        )


class PdfOnlyMatcher(BaseMatcher):
    def filter_matches(self, matches):
        return [path for path in matches if path.lower().endswith('.pdf')]

    def find_file_by_article_and_size(self, article, size_from_pdf, store_name, allowed_extensions=None, size_ranges=None, index=None, include_override=True):
        def search_func(art, size, store, supplied_index):
            index = get_index_for_store(store) if supplied_index is None else supplied_index
            return self.filter_matches(self._lookup(index, art))

        return self.find_with_override(
            article, size_from_pdf, store_name, search_func,
            allowed_extensions=allowed_extensions, size_ranges=size_ranges,
            index=index, include_override=include_override,
        )


class KristabellMatcher(BaseMatcher):
    def article_candidates(self, article):
        return [normalize_article(str(article or "").replace("/", " "))]

    def find_file_by_article_and_size(self, article, size_from_pdf, store_name, allowed_extensions=None, size_ranges=None, index=None, include_override=True):
        def search_func(art, size, store, supplied_index):
            index = get_index_for_store(store) if supplied_index is None else supplied_index
            clean_article = self.article_candidates(art)[0]
            return self._lookup(index, clean_article)

        effective_ranges = KRISTABELL_SIZE_RANGES if size_ranges is None else size_ranges
        return self.find_with_override(
            article, size_from_pdf, store_name, search_func,
            allowed_extensions=allowed_extensions, size_ranges=effective_ranges,
            index=index, include_override=include_override,
        )


class SellerMatcher(BaseMatcher):
    """Find Seller prints whose filename identifies one of two size ranges."""

    SMALL_RANGE = "128-140"
    LARGE_RANGE = "146-158"
    SMALL_CATEGORY_MARKERS = ("костюм", "шорты")

    @classmethod
    def _split_seller_article(cls, article, fallback_size):
        """Return category, print article and embedded size from Seller input."""
        parts = [part.strip() for part in str(article or "").split("/")]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            return "", "", str(fallback_size or "").strip()
        if len(parts) == 2:
            return parts[0], parts[1], str(fallback_size or "").strip()
        return parts[0], "/".join(parts[1:-1]).strip(), parts[-1]

    @classmethod
    def _select_range(cls, category, size):
        category_key = normalize_article(category)
        if any(marker in category_key for marker in cls.SMALL_CATEGORY_MARKERS):
            return cls.SMALL_RANGE

        size_key = str(size or "").strip()
        if size_key.isdecimal():
            numeric_size = int(size_key)
            if 128 <= numeric_size <= 140:
                return cls.SMALL_RANGE
            if 146 <= numeric_size <= 158:
                return cls.LARGE_RANGE
            return cls.SMALL_RANGE
        return cls.LARGE_RANGE

    def find_file_by_article_and_size(
        self, article, size_from_pdf, store_name, allowed_extensions=None,
        size_ranges=None, index=None, include_override=True,
    ):
        category, print_article, embedded_size = self._split_seller_article(
            article, size_from_pdf,
        )
        matches = []
        if print_article:
            index = get_index_for_store(store_name) if index is None else index
            print_range = self._select_range(category, embedded_size)
            key = normalize_article(f"{print_article} ({print_range})")
            matches = self._filter_extensions(self._lookup(index, key), allowed_extensions)
        if matches:
            return matches

        override_path = (
            self._check_manual_override(article, embedded_size, store_name)
            if include_override else None
        )
        return [override_path] if override_path else []


MATCHER_CLASSES = {
    "Simple": SimpleMatcher,
    "Rozenberg": RozenbergMatcher,
    "Alekseev": AlekseevMatcher,
    "PdfOnly": PdfOnlyMatcher,
    "Kristabell": KristabellMatcher,
    "Seller": SellerMatcher,
}

MATCHER_LABELS = {
    "Simple": "Simple — точное совпадение",
    "Rozenberg": "Rozenberg — артикул до дефиса",
    "Alekseev": "Alekseev — суффиксы Black/White",
    "PdfOnly": "PdfOnly — только PDF",
    "Kristabell": "Kristabell — диапазоны размеров",
    "Seller": "Seller — артикул и диапазон принта",
}


def get_matcher_options():
    """Return stable matcher names and user-facing descriptions."""
    return [
        (name, MATCHER_LABELS.get(name, name))
        for name in MATCHER_CLASSES
    ]


def resolve_matcher_name(store_name, preferred_name=None):
    """Resolve an explicit per-store matcher with legacy YAML fallback."""
    if preferred_name in MATCHER_CLASSES:
        return preferred_name

    config = load_matcher_config() or {}
    matcher_name = config.get("matcher_map", {}).get(
        store_name,
        config.get("default_matcher", "Simple"),
    )
    return matcher_name if matcher_name in MATCHER_CLASSES else "Simple"


def get_matcher_for_store(store_name, matcher_name=None):
    resolved_name = resolve_matcher_name(store_name, matcher_name)
    return MATCHER_CLASSES[resolved_name]()
