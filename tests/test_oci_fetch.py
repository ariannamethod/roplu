"""Exercise the OCI guest's bounded download helper without network or SDK."""

from contextlib import chdir, redirect_stderr, redirect_stdout
from email.message import Message
import errno
from io import BytesIO, StringIO
from pathlib import Path
import socket
import ssl
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from roplu.provisioning import oci_fetch


def http(status: int) -> HTTPError:
    return HTTPError(
        "https://example.invalid/synthetic", status, "synthetic", Message(), BytesIO()
    )


class OciFetchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.sleep = self.enterContext(patch.object(oci_fetch.time, "sleep"))

    def test_success_keeps_download_and_does_not_retry(self):
        output = Path("model.gguf")
        download = Mock(side_effect=lambda: output.write_bytes(b"complete"))
        oci_fetch.fetch({"download": download})
        download.assert_called_once_with()
        self.sleep.assert_not_called()
        self.assertEqual(output.read_bytes(), b"complete")

    def test_nontransient_failures_exit_without_disclosing_details_or_retrying(self):
        for error, code in (
            (http(401), 54),
            (http(403), 54),
            (http(429), 55),
            (http(404), 56),
            (http(499), 56),
            (http(600), 56),
            (URLError(ssl.SSLError("certificate")), 52),
            (OSError(errno.ENOSPC, "full"), 59),
            (OSError(errno.EIO, "io"), 57),
            (ValueError("wrong digest"), 46),
            (RuntimeError("unexpected"), 58),
        ):
            with self.subTest(error=error):
                self.assertEqual(oci_fetch.classify(error), code)
                download = Mock(side_effect=error)
                output = StringIO()
                with redirect_stdout(output), redirect_stderr(output):
                    with self.assertRaises(SystemExit) as exit_info:
                        oci_fetch.fetch({"download": download})
                self.assertEqual(exit_info.exception.code, code)
                self.assertEqual(output.getvalue(), "")
                download.assert_called_once_with()
                self.sleep.assert_not_called()

    def test_transient_failures_stop_after_second_attempt(self):
        for error, code in (
            (URLError(socket.gaierror("DNS")), 51),
            (URLError(ConnectionResetError()), 53),
            (TimeoutError(), 44),
            (URLError(TimeoutError()), 44),
            (http(500), 56),
            (http(503), 56),
            (http(599), 56),
        ):
            with self.subTest(error=error):
                self.assertEqual(oci_fetch.classify(error), code)
                self.sleep.reset_mock()
                download = Mock(side_effect=error)
                with self.assertRaises(SystemExit) as exit_info:
                    oci_fetch.fetch({"download": download})
                self.assertEqual(exit_info.exception.code, code)
                self.assertEqual(download.call_count, 2)
                self.sleep.assert_called_once()

    def test_retry_removes_only_pinned_inputs_before_exclusive_creation(self):
        names = ("model.gguf", "llama.tar.gz", "gomp.deb")
        other = Path("unrelated.gguf")
        other.write_bytes(b"leave alone")
        attempts = 0

        def download():
            nonlocal attempts
            attempts += 1
            for name in names:
                with open(name, "xb") as stream:
                    stream.write(b"partial" if attempts == 1 else b"verified")
            if attempts == 1:
                raise URLError(ConnectionResetError())

        oci_fetch.fetch({"download": download})
        self.assertEqual(attempts, 2)
        self.sleep.assert_called_once()
        for name in names:
            self.assertEqual(Path(name).read_bytes(), b"verified")
        self.assertEqual(other.read_bytes(), b"leave alone")

    def test_retry_reports_last_failure_even_when_first_was_transient(self):
        download = Mock(side_effect=[http(503), ValueError("wrong digest")])
        with self.assertRaises(SystemExit) as exit_info:
            oci_fetch.fetch({"download": download})
        self.assertEqual(exit_info.exception.code, 46)
        self.assertEqual(download.call_count, 2)
        self.sleep.assert_called_once()

    def test_unremovable_partial_file_stops_with_local_error(self):
        download = Mock(side_effect=http(503))
        with patch.object(Path, "unlink", side_effect=PermissionError("private")):
            with self.assertRaises(SystemExit) as result:
                oci_fetch.fetch({"download": download})
        self.assertEqual(result.exception.code, 57)
        download.assert_called_once()
        self.sleep.assert_not_called()
