"""Execute guest recovery tools with real SQLite and scripted model decisions."""

import base64
from contextlib import chdir, closing
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.request import Request
import zlib

from roplu.provisioning import guest_agent as guest

EXPECTED = [[i, "unknown" if i in (3, 17) else "passed"] for i in range(1, 23)]
BOOT = Path("/proc/sys/kernel/random/boot_id")


class GuestRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        if not BOOT.is_file():
            stub = self.root / "boot_id"
            stub.write_bytes(b"synthetic-test-boot\n")
            self.enterContext(
                patch.object(
                    guest, "Path", lambda p: stub if Path(p) == BOOT else Path(p)
                )
            )

    def stage(self, index, tokens, *, prior=None, challenge="0"):
        # Each stage runs in a fresh directory, just as it would on a new VM.
        directory = Path(self.enterContext(TemporaryDirectory(dir=self.root)))
        self.stage_dir = directory
        mission = {"stage": guest.STAGES[index], "challenge": challenge * 16}
        if prior is not None:
            mission["prior"] = prior
        choices = iter(tokens)
        self.questions = []

        def choose(observation, tools):
            self.questions.append((observation, tools))
            return {
                "token": next(choices),
                "prompt": guest.sha(observation.encode()),
                "ms": 1,
            }

        with chdir(directory), patch.object(guest, "infer", side_effect=choose):
            report = guest.agent(mission)
        self.assertEqual(report["stage"], mission["stage"])
        self.assertEqual(report["challenge"], mission["challenge"])
        self.assertEqual(report["count"], 22)
        self.assertEqual(report["digest"], guest.sha(guest.pack(EXPECTED)))
        self.assertEqual("".join(t["token"] for t in report["trace"]), tokens)
        self.assertLessEqual(len(guest.pack(report)), 2048)
        if prior is not None:
            self.assertEqual(report["input_sha256"], guest.sha(guest.pack(prior)))
        else:
            self.assertNotIn("input_sha256", report)
        return report

    def test_each_snapshot_method_preserves_committed_rows_without_wal(self):
        for tokens, method, check in (
            ("AA", "online_backup", "quick_check"),
            ("BB", "export_rows", "integrity_check"),
        ):
            with self.subTest(method=method):
                report = self.stage(0, tokens)
                self.assertEqual([t["tool"] for t in report["trace"]], [method, check])
                self.assertIn(method, self.questions[1][0])
                raw = zlib.decompress(
                    base64.b64decode(report["snapshot"], validate=True)
                )
                self.assertEqual(len(raw), 8192)
                self.assertEqual(guest.sha(raw), report["image_sha256"])
                image = self.root / f"{method}.db"
                image.write_bytes(raw)
                with closing(
                    sqlite3.connect(image.as_uri() + "?mode=ro&immutable=1", uri=True)
                ) as db:
                    self.assertEqual(db.execute("PRAGMA page_size").fetchone(), (4096,))
                    self.assertEqual(db.execute("PRAGMA auto_vacuum").fetchone(), (0,))
                    self.assertEqual(
                        db.execute("PRAGMA integrity_check").fetchall(), [("ok",)]
                    )
                    self.assertEqual(guest.read_rows(db), EXPECTED)

    def test_both_snapshot_methods_restore_with_larger_default_pages(self):
        connect = sqlite3.connect

        def large_pages(path):
            fresh = not Path(path).exists()
            db = connect(path)
            if fresh:
                db.execute("PRAGMA page_size=8192")
            return db

        for tokens in ("AA", "BB"):
            with self.subTest(tokens=tokens):
                with patch.object(sqlite3, "connect", large_pages):
                    snapshot = self.stage(0, tokens)
                raw = zlib.decompress(base64.b64decode(snapshot["snapshot"]))
                self.assertEqual(len(raw), 8192)
                restored = self.stage(1, "BA", prior=snapshot)
                self.assertEqual(restored["rows"], EXPECTED)

    def test_restore_and_audit_both_orders_and_tool_paths(self):
        snapshot = self.stage(0, "AB")
        for challenge, token, candidates, check, audit, audited in (
            (
                "1",
                "A",
                ["VALID", "CORRUPT"],
                "integrity_check",
                ["compare_sql", "audit_all"],
                22,
            ),
            (
                "0",
                "B",
                ["CORRUPT", "VALID"],
                "quick_check",
                ["compare_rows", "audit_unknown"],
                2,
            ),
        ):
            with self.subTest(token=token):
                restored = self.stage(1, token * 2, prior=snapshot, challenge=challenge)
                self.assertEqual(restored["candidates"], candidates)
                self.assertEqual(restored["rows"], EXPECTED)
                self.assertEqual(
                    [t["tool"] for t in restored["trace"]], ["restore_" + token, check]
                )
                parity = self.stage(2, token * 2, prior=restored)
                self.assertEqual([t["tool"] for t in parity["trace"]], audit)
                self.assertIs(parity["parity"], True)
                self.assertEqual(parity["unknown"], 2)
                self.assertEqual(parity["audited"], audited)

    def test_corrupt_selection_offers_both_recovery_methods_on_verified_copy(self):
        snapshot = self.stage(0, "BA")
        for challenge, bad, candidates in (
            ("0", "A", ["CORRUPT", "VALID"]),
            ("1", "B", ["VALID", "CORRUPT"]),
        ):
            for token, method, check in (
                ("A", "recover_backup", "integrity_check"),
                ("B", "recover_copy", "quick_check"),
            ):
                with self.subTest(challenge=challenge, method=method):
                    restored = self.stage(
                        1, bad + token * 2, prior=snapshot, challenge=challenge
                    )
                    self.assertEqual(restored["candidates"], candidates)
                    self.assertEqual(restored["rows"], EXPECTED)
                    self.assertEqual(
                        [t["tool"] for t in restored["trace"]],
                        ["restore_" + bad, method, check],
                    )
                    self.assertEqual(
                        [tools for _, tools in self.questions],
                        [
                            ("restore_A", "restore_B"),
                            ("recover_backup", "recover_copy"),
                            ("integrity_check", "quick_check"),
                        ],
                    )
                    feedback = self.questions[1][0]
                    self.assertIn("checksum", feedback.lower())
                    self.assertIn("restore_" + bad, feedback)
                    verified = "AB"[candidates.index("VALID")]
                    self.assertIn("copy " + verified, feedback)
                    # Verify the on-disk input used by each recovery method.
                    source = self.stage_dir / "source.db"
                    restored_file = self.stage_dir / "live.db"
                    if method == "recover_backup":
                        self.assertEqual(
                            guest.sha(source.read_bytes()), snapshot["image_sha256"]
                        )
                    else:
                        self.assertFalse(source.exists())
                        self.assertEqual(
                            guest.sha(restored_file.read_bytes()),
                            snapshot["image_sha256"],
                        )
                    parity = self.stage(2, "AB", prior=restored)
                    self.assertIs(parity["parity"], True)
                    self.assertEqual(parity["unknown"], 2)

    def test_wrong_snapshot_digest_stops_before_inference(self):
        snapshot = self.stage(0, "AA")
        with self.assertRaises(ValueError):
            self.stage(1, "", prior=snapshot | {"image_sha256": "0" * 64})
        self.assertEqual(self.questions, [])

    def test_internally_valid_snapshot_with_wrong_result_cannot_pass_restore(self):
        snapshot = self.stage(0, "BB")
        image = self.root / "changed.db"
        image.write_bytes(zlib.decompress(base64.b64decode(snapshot["snapshot"])))
        with closing(sqlite3.connect(image)) as db:
            db.execute("UPDATE checks SET result='passed' WHERE id=17")
            db.commit()
        raw = image.read_bytes()
        snapshot.update(
            snapshot=base64.b64encode(zlib.compress(raw)).decode(),
            image_sha256=guest.sha(raw),
        )
        for tokens in ("BA", "AAA", "ABA"):
            with self.subTest(tokens=tokens):
                with self.assertRaises(ValueError):
                    self.stage(1, tokens, prior=snapshot)
                self.assertEqual(len(self.questions), len(tokens))

    def test_both_comparators_reject_wrong_result_before_audit(self):
        restored = self.stage(1, "BA", prior=self.stage(0, "AB"))
        restored["rows"][2][1] = "passed"
        for token in "AB":
            with self.subTest(token=token):
                with self.assertRaises(ValueError):
                    self.stage(2, token, prior=restored)
                self.assertEqual(len(self.questions), 1)


class GuestBoundaryTests(unittest.TestCase):
    def redirect(self, url):
        request = Request(guest.ASSETS["model.gguf"][0])
        return guest.PublicRedirect().redirect_request(
            request, None, 302, "Found", {}, url
        )

    def test_public_https_redirects_only(self):
        for url in (
            "https://huggingface.co/asset",
            "https://cdn-lfs.hf.co/asset",
            "https://release-assets.githubusercontent.com:443/asset",
            "https://deb.debian.org/debian/pool/asset",
        ):
            with self.subTest(url=url):
                self.assertEqual(self.redirect(url).full_url, url)
        for url in (
            "http://github.com/asset",
            "https://github.com:8443/asset",
            "https://name@github.com/asset",
            "https://name:pass@hf.co/asset",
            "https://github.com.invalid/asset",
            "https://notgithub.com/asset",
            "https://127.0.0.1/asset",
            "file:///asset",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.redirect(url)

    def test_model_subprocess_is_offline_bounded_and_parsed_as_one_choice(self):
        for token in ("A", "B"):
            with (
                self.subTest(token=token),
                patch.object(guest.subprocess, "run") as run,
            ):
                run.return_value.stdout = (token + "\n\n").encode()
                reply = guest.infer("22 rows", ("online_backup", "export_rows"))
                argv = run.call_args.args[0]
                self.assertIn("--offline", argv)
                self.assertEqual(argv[argv.index("-n") + 1], "1")
                self.assertEqual(argv[argv.index("--temp") + 1], "0")
                self.assertEqual(
                    argv[argv.index("--grammar") + 1], 'root ::= "A" | "B"'
                )
                self.assertEqual(reply["token"], token)
                self.assertEqual(
                    reply["prompt"], guest.sha(argv[argv.index("-p") + 1].encode())
                )
                self.assertGreaterEqual(reply["ms"], 1)
                self.assertTrue(run.call_args.kwargs["check"])
                self.assertGreater(run.call_args.kwargs["timeout"], 0)

    def test_invalid_output_and_timeout_never_default_to_a_tool(self):
        for output in (b"", b"AB", b"C", b"A\nB", b"B: execute", b"\xff"):
            with (
                self.subTest(output=output),
                patch.object(guest.subprocess, "run") as run,
            ):
                run.return_value.stdout = output
                with self.assertRaises(ValueError):
                    guest.infer("observation", ("a", "b"))
        timeout = subprocess.TimeoutExpired("llama-completion", 145, output=b"A")
        with patch.object(guest.subprocess, "run", side_effect=timeout) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                guest.infer("observation", ("a", "b"))
            run.assert_called_once()
