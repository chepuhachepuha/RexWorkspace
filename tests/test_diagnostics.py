from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from rex_workspace.articles.core import logger


class DiagnosticsTests(unittest.TestCase):
    def test_shutdown_flushes_correlated_timings_and_masks_credentials(self):
        with TemporaryDirectory() as directory:
            logger.setup_logging(directory)
            path = Path(logger.get_log_file_path())
            try:
                with logger.operation("TEST", "parent"):
                    parent_id = logger.current_operation_id()
                    with self.assertRaises(ValueError):
                        with logger.operation("TEST", "child") as result:
                            child_id = logger.current_operation_id()
                            result["http_status"] = 429
                            raise ValueError("Authorization: Bearer test-private-value")
                logger.log_event("TEST", "credentials", trigu_api_key="another-private-value")
            finally:
                logger.shutdown_logging()
            content = path.read_text(encoding="utf-8")
            self.assertRegex(content, rf"\| child \| .*phase=start; parent_id={parent_id}; operation_id={child_id}")
            self.assertRegex(content, rf"\| child \| .*phase=finish; status=error; parent_id={parent_id}; duration_ms=")
            self.assertIn("http_status=429", content)
            self.assertIn("Authorization: ***", content)
            self.assertIn("trigu_api_key=***", content)
            self.assertNotIn("private-value", content)

    def test_retention_and_rotation_keep_the_current_and_previous_segment(self):
        with TemporaryDirectory() as directory, patch.object(logger, "MAX_LOG_BYTES", 12):
            today = date.today()
            path = Path(directory) / f"{today}.log"
            archive = path.with_suffix(".1.log")
            expired = Path(directory) / f"{today - timedelta(days=30)}.1.log"
            expired.touch()
            logger._LogWriter._append(str(path), b"first batch\n")
            logger._LogWriter._append(str(path), b"second\n")
            logger._LogWriter._append(str(path), b"third\n")
            logger._cleanup_old_logs(directory, today)
            self.assertEqual(path.read_bytes(), b"third\n")
            self.assertEqual(archive.read_bytes(), b"second\n")
            self.assertFalse(expired.exists())
