import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path

from rex_workspace.yandex_disk import (
    YandexCredentialError,
    YandexDiskClient,
    YandexDiskError,
    YandexDiskService,
    YandexTokenStore,
)


class YandexTokenStoreTests(unittest.TestCase):
    def test_age_round_trip_replace_delete_and_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = YandexTokenStore(root / "token.age", root / "identity.txt")

            store.save("first-secret-token")

            self.assertEqual(store.load(), "first-secret-token")
            self.assertNotIn(b"first-secret-token", store.token_path.read_bytes())
            self.assertEqual(store.token_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(store.identity_path.stat().st_mode & 0o777, 0o600)

            store.save("second-secret-token")
            self.assertEqual(store.load(), "second-secret-token")
            self.assertNotIn(b"second-secret-token", store.token_path.read_bytes())

            store.delete()
            self.assertEqual(store.load(), "")
            self.assertFalse(store.identity_path.exists())

    def test_missing_or_corrupt_identity_is_reported_without_ciphertext_details(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = YandexTokenStore(root / "token.age", root / "identity.txt")
            store.save("private-token")
            store.identity_path.unlink()

            with self.assertRaisesRegex(YandexCredentialError, "Не найден ключ"):
                store.load()

            store.identity_path.write_text("broken", encoding="utf-8")
            with self.assertRaises(YandexCredentialError) as context:
                store.load()
            self.assertNotIn("private-token", str(context.exception))

    def test_corrupt_age_file_is_reported_without_raw_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = YandexTokenStore(root / "token.age", root / "identity.txt")
            store.save("private-token")
            store.token_path.write_bytes(b"not-an-age-file")

            with self.assertRaises(YandexCredentialError) as context:
                store.load()
            self.assertNotIn("private-token", str(context.exception))


class YandexDiskClientTests(unittest.TestCase):
    def test_connection_uses_oauth_header_without_exposing_token(self):
        calls = []

        def transport(url, headers, timeout):
            calls.append((url, headers, timeout))
            return {"_embedded": {"items": [], "total": 0, "offset": 0, "limit": 1}}

        client = YandexDiskClient("secret-token", transport=transport)
        result = client.check_connection()

        self.assertEqual(result["folder_count"], 0)
        self.assertEqual(calls[0][1]["Authorization"], "OAuth secret-token")
        self.assertNotIn("secret-token", calls[0][0])

    def test_unicode_path_pagination_and_folder_filtering(self):
        offsets = []

        def transport(url, _headers, _timeout):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            offsets.append(int(query["offset"][0]))
            self.assertEqual(query["path"][0], "/Архив/Заказы")
            offset = offsets[-1]
            items = (
                [
                    {"name": "Папка Б", "path": "disk:/Архив/Заказы/Папка Б", "type": "dir"},
                    {"name": "file.pdf", "path": "disk:/Архив/Заказы/file.pdf", "type": "file"},
                ]
                if offset == 0
                else [{"name": "Папка А", "path": "disk:/Архив/Заказы/Папка А", "type": "dir"}]
            )
            return {"_embedded": {"items": items, "total": 4, "offset": offset, "limit": 2}}

        client = YandexDiskClient("token", transport=transport)
        folders = client.list_all_folders("/Архив/Заказы", limit=2)

        self.assertEqual(offsets, [0, 2])
        self.assertEqual({folder.name for folder in folders}, {"Папка А", "Папка Б"})
        self.assertTrue(all(folder.path.startswith("/") for folder in folders))

    def test_known_http_and_network_errors_are_normalised(self):
        error = urllib.error.HTTPError("https://example.invalid", 401, "Unauthorized secret-token", {}, None)
        original = urllib.request.urlopen
        try:
            urllib.request.urlopen = lambda *_args, **_kwargs: (_ for _ in ()).throw(error)
            with self.assertRaises(YandexDiskError) as context:
                YandexDiskClient._request_json("https://example.invalid", {}, 1)
            self.assertEqual(context.exception.status, 401)
            self.assertNotIn("secret-token", str(context.exception))
        finally:
            urllib.request.urlopen = original

        original = urllib.request.urlopen
        try:
            urllib.request.urlopen = lambda *_args, **_kwargs: (_ for _ in ()).throw(urllib.error.URLError("private detail"))
            with self.assertRaisesRegex(YandexDiskError, "Не удалось подключиться") as context:
                YandexDiskClient._request_json("https://example.invalid", {}, 1)
            self.assertNotIn("private detail", str(context.exception))
        finally:
            urllib.request.urlopen = original

    def test_empty_token_is_rejected_before_transport(self):
        with self.assertRaisesRegex(YandexDiskError, "не настроен"):
            YandexDiskClient("").check_connection()

    def test_failed_verification_does_not_replace_saved_token(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = YandexTokenStore(root / "token.age", root / "identity.txt")
            store.save("working-token")

            def reject(_url, _headers, _timeout):
                raise YandexDiskError("Токен Яндекс Диска недействителен", status=401)

            service = YandexDiskService(store, transport=reject)
            with self.assertRaises(YandexDiskError):
                service.verify("invalid-token")

            self.assertEqual(store.load(), "working-token")
            self.assertTrue(service.has_token)


if __name__ == "__main__":
    unittest.main()
