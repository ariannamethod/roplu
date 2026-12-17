"""Opt-in browser checks against local fixtures. No browser dependency for normal CI."""

import os
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from fake_engine import FakeEngine
from roplu.execution import attempts, reservations, runner
from roplu.workers import peers, registry
from roplu import platforms
from roplu.api import views
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.api.server import make_server
from roplu.execution.workload import demo


def peer_samples(db):
    """Read the normal status projection over synthetic local observations."""
    now = datetime.now(UTC)

    def seen(minutes):
        return (now - timedelta(minutes=minutes)).isoformat() if minutes else None

    hosts = [
        ("ci-north", "debian", "OK", 1),
        ("lab-west", "nas", "STALE", 180),
        ("ci-spare", "debian", "DRAINED", 1),
        ("lab-old", "nas", "REVOKED", 1440),
        ("lab-new", "nas", "UNKNOWN", None),
    ]
    jobs = [
        ("a", "lab-west", "checkout-west", "HOLD", "SUCCEEDED", 184),
        ("b", "ci-spare", "build-sample", "NOT_STARTED", None, 23),
        ("c", "lab-new", "shipping-smoke", "PENDING", None, 12),
        ("d", "ci-north", "invoice-spec", "RELEASED", "SUCCEEDED", 3),
    ]
    with db.write() as conn:
        for key, platform, state, age in hosts:
            peers._put(
                conn,
                "peer:" + key,
                dict(
                    id=key,
                    platform=platform,
                    last_seen=seen(age),
                    free=state == "OK",
                    draining=state == "DRAINED",
                    revoked=state == "REVOKED",
                ),
            )
        for char, key, task, phase, outcome, age in jobs:
            peers._put(
                conn,
                "dispatch:" + char * 32,
                dict(
                    id=char * 32,
                    peer=key,
                    task=task,
                    revision="sha256:" + char * 64,
                    created_at=seen(age),
                    phase=phase,
                    outcome=outcome,
                ),
            )


@contextmanager
def controller(home):
    cfg = Config(home)
    db = Database(cfg.home)
    for worker, slot in [
        ("tests", "blue"),
        ("tests", "green"),
        ("build", "west"),
        ("build", "east"),
    ]:
        registry.register(db, "local", worker, slot)
    for i in range(19):
        runner.submit(
            db, FakeEngine(exit_code=i % 2), cfg, "checkout-tests", "blue", demo()
        )
    key = reservations.reserve(
        db, "invoice-format", "green", "a" * 40, IMAGE, cfg.limits(), "test-daemon"
    )
    attempts.hold(db, key, "worker lost")
    engine = FakeEngine()
    with patch.object(engine, "remove"):
        held = runner.submit(db, engine, cfg, "shipping-rate", "west", demo())
    assert held["phase"] == "HOLD" and held["outcome"] == "SUCCEEDED"
    platforms.ingest(
        db,
        "aws-ec2",
        b'{"schema":"roplu.inventory.v1","platform":"aws-ec2","resources":[{"id":"sample"}],"quota_free":2}',
        (datetime.now(UTC) - timedelta(minutes=3)).isoformat(),
    )
    platforms.unavailable(
        db,
        "azure-vm",
        "missing-client",
        (datetime.now(UTC) - timedelta(minutes=4)).isoformat(),
    )
    platforms.ingest(db, "gcp-compute", b"[]", datetime.now(UTC).isoformat())
    peer_samples(db)
    with make_server(db) as server:
        before = views.overview(db)
        thread = Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", held["id"]
        finally:
            server.shutdown()
            thread.join(2)
        after = views.overview(db)
        for name in (
            "attempts",
            "pending",
            "last_event_seq",
            "resources",
            "workers",
            "dispatches",
            "peers",
        ):
            assert before[name] == after[name]


@unittest.skipUnless(os.getenv("ROPLU_CONSOLE_BROWSER"), "opt-in local browser check")
class ConsoleBrowserTests(unittest.TestCase):
    def test_console(self):
        from playwright.sync_api import sync_playwright

        browser = os.environ["ROPLU_CONSOLE_BROWSER"]
        with (
            TemporaryDirectory() as tmp,
            controller(Path(tmp).resolve() / "state") as (base, held),
            sync_playwright() as pw,
        ):
            if browser == "chrome":
                engine = pw.chromium.launch(
                    channel="chrome", args=["--disable-background-networking"]
                )
            else:
                engine = {"firefox": pw.firefox, "webkit": pw.webkit}[browser].launch()
            try:
                for width, height in [(1440, 960), (390, 844), (768, 960), (320, 740)]:
                    with self.subTest(browser=browser, width=width):
                        self.check_page(engine, base, held, width, height)
            finally:
                engine.close()

    def check_page(self, engine, base, held, width, height):
        page = engine.new_page(
            viewport={"width": width, "height": height}, reduced_motion="reduce"
        )
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.add_init_script("""Object.defineProperty(navigator, "clipboard", {
            value: {writeText: async text => {window.lastCopy = text;}}});""")

        def local_only(route):
            if route.request.method != "GET" or not route.request.url.startswith(
                base + "/"
            ):
                errors.append("Unexpected request")
                route.abort()
            else:
                route.continue_()

        def capture(name):
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth"), width
            )
            self.assertFalse(
                page.evaluate("""[...document.querySelectorAll('.table-wrap')]
                .some(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)""")
            )
            shots = os.environ.get("ROPLU_CONSOLE_SHOTS")
            if shots and width in (1440, 390):
                page.screenshot(
                    path=Path(shots) / f"{name}-{width}.png",
                    full_page=name not in ("record", "audit", "fleet", "attempts"),
                )

        def view(name):
            page.click(f'[data-view="{name}"]')
            page.wait_for_selector(f"#{name}")

        page.route("**/*", local_only)
        page.goto(base + "/")
        page.wait_for_selector("#recent tbody button")
        capture("overview")
        view("fleet")
        self.assertEqual(page.url, base + "/#fleet")
        page.reload()
        page.wait_for_selector("#fleet-list tbody tr")
        self.assertEqual(
            page.locator("#fleet-list tbody tr").count(), len(platforms.CATALOG)
        )
        capture("fleet")
        page.fill("#fleet-search", "debian")
        self.assertEqual(page.locator("#fleet-list tbody tr").count(), 1)
        page.select_option("#fleet-filter", "stale")
        self.assertIn("No matches", page.inner_text("#fleet-list"))
        page.click("#fleet-clear")
        page.select_option("#fleet-filter", "unavailable")
        page.fill("#fleet-search", "missing client")
        self.assertEqual(page.locator("#fleet-list tbody tr").count(), 1)
        self.assertIn("Missing client", page.inner_text("#fleet-list"))
        self.assertEqual(page.locator("#fleet-list time").count(), 1)
        resources = page.locator('#fleet-list td[data-label="Resources"]')
        self.assertEqual(resources.text_content(), "—")
        capture("unavailable")
        page.click("#fleet-clear")
        page.fill("#fleet-search", "gcp-compute")
        self.assertEqual(resources.text_content(), "0")
        page.click("#fleet-clear")
        page.select_option("#kind-filter", "function")
        self.assertEqual(
            page.locator("#fleet-list tbody tr").count(),
            sum(row[1] == "function" for row in platforms.CATALOG.values()),
        )
        page.click("#show-peers")
        self.assertEqual(page.locator("#fleet-list tbody tr").count(), 5)
        capture("peers")
        page.select_option("#fleet-filter", "REVOKED")
        self.assertEqual(page.locator("#fleet-list tbody tr").count(), 1)
        page.click("#fleet-clear")
        page.click('[aria-label="Review 1 pending for lab-new"]')
        self.assertEqual(page.input_value("#peer-filter"), "lab-new")
        self.assertEqual(page.input_value("#fleet-filter"), "UNRESOLVED")
        self.assertEqual(page.locator("#fleet-list tbody tr").count(), 1)
        self.assertIn("shipping-smoke", page.inner_text("#fleet-list"))
        page.click("#fleet-clear")
        self.assertEqual(page.locator("#fleet-list tbody tr").count(), 4)
        self.assertIn(
            "PENDING", page.locator("#fleet-list tbody tr").first.inner_text()
        )
        capture("peer-jobs")
        for action, char in [
            ("recover lab-new", "c"),
            ("recover lab-west", "a"),
            ("receipt", "d"),
            ("receipt", "b"),
        ]:
            text = f"roplu peer {action} {char * 32}"
            page.click(f'[aria-label="Copy {text}"]')
            self.assertEqual(page.evaluate("window.lastCopy"), text)
        page.select_option("#peer-filter", "ci-north")
        self.assertEqual(page.locator("#fleet-list tbody tr").count(), 1)
        page.select_option("#fleet-filter", "NOT_STARTED")
        self.assertIn("No matches", page.inner_text("#fleet-list"))
        page.click("#fleet-clear")
        page.fill("#fleet-search", "sha256:bbbb")
        self.assertIn("build-sample", page.inner_text("#fleet-list"))
        self.assertEqual(page.locator("#fleet-list tbody tr").count(), 1)
        page.click("#show-platforms")
        view("workers")
        capture("workers")
        view("attempts")
        capture("attempts")
        view("audit")
        page.wait_for_selector("#audit-list tbody button")
        self.assertEqual(page.locator("#audit-list tbody tr").count(), 100)
        self.assertIn("HOLD", page.locator("#audit-list tbody tr").first.inner_text())
        capture("audit")
        page.click("#older")
        page.wait_for_selector("#newer:enabled")
        self.assertTrue(page.is_disabled("#older"))
        page.click("#newer")
        page.wait_for_selector("#older:enabled")
        page.select_option("#audit-filter", "HOLD")
        page.fill("#audit-search", held[:12])
        self.assertEqual(page.locator("#audit-list tbody tr").count(), 1)
        page.click("#audit-list tbody button")
        page.wait_for_selector("#record a")
        self.assertIn(held, page.inner_text("#record"))
        capture("record")
        page.keyboard.press("Escape")
        page.click("#audit-clear")
        view("overview")
        page.click("#recovery-check")
        self.assertTrue(
            page.locator("#recovery-title").evaluate(
                "node => document.activeElement === node"
            )
        )
        capture("recovery")
        page.select_option("#recovery-filter", "HOLD")
        page.fill("#recovery-search", "shipping")
        self.assertEqual(page.locator("#recovery-list article").count(), 1)
        page.click("#recovery-list summary")
        page.click(f'[aria-label="Copy roplu reconcile {held}"]')
        self.assertEqual(page.evaluate("window.lastCopy"), f"roplu reconcile {held}")
        page.fill("#recovery-search", "invoice")
        page.click("#recovery-list summary")
        self.assertIn("roplu withdraw", page.inner_text("#recovery-list"))
        page.click("#recovery-clear")
        view("settings")
        capture("settings")
        page.click("#pause")
        self.assertEqual(page.inner_text("#pause"), "Resume updates")
        self.assertEqual(errors, [])
        page.close()


if __name__ == "__main__":
    unittest.main()
