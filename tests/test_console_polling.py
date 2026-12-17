"""Opt-in browser regressions for polling and ordering dashboard data."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from test_console_browser import controller


CONTROL_POLLING = """(() => {
  const read = window.fetch.bind(window);
  const waiting = [];
  window.setInterval = callback => { window.pollOnce = callback; return 1; };
  window.pollNewAuditEvent = () => {
    window.newAuditEvent = true;
    window.pollOnce();
  };

  window.releaseAudit = () => waiting.splice(0).forEach(resolve => resolve());
  window.fetch = async (path, options) => {
    if (window.holdAudit && path.startsWith('/api/v1/events?')) {
      document.body.dataset.auditWaiting = "true";
      await new Promise(resolve => waiting.push(resolve));
    }
    const result = await read(path, options);
    if ((window.omitLastReport || window.newAuditEvent) &&
        path === '/api/v1/status' && result.ok) {
      const status = await result.json();
      if (window.omitLastReport) {
        const local = status.platforms.find(platform => platform.id === 'local');
        local.observed_at = null;
      }
      if (window.newAuditEvent) status.last_event_seq++;
      return Response.json(status);
    }
    return result;
  };
})();"""


@unittest.skipUnless(os.getenv("ROPLU_CONSOLE_BROWSER"), "opt-in local browser check")
class ConsolePollingTests(unittest.TestCase):
    def test_polling_regressions(self):
        from playwright.sync_api import sync_playwright

        browser = os.environ["ROPLU_CONSOLE_BROWSER"]
        with (
            TemporaryDirectory() as tmp,
            controller(Path(tmp).resolve() / "state") as (base, _held),
            sync_playwright() as pw,
        ):
            if browser == "chrome":
                engine = pw.chromium.launch(
                    channel="chrome", args=["--disable-background-networking"]
                )
            else:
                engine = {"firefox": pw.firefox, "webkit": pw.webkit}[browser].launch()
            try:
                for check in (
                    self.check_audit_focus,
                    self.check_older_navigation,
                    self.check_missing_last_report,
                ):
                    with self.subTest(browser=browser, check=check.__name__):
                        page = engine.new_page(viewport={"width": 1440, "height": 960})
                        page.set_default_timeout(10000)
                        page.add_init_script(CONTROL_POLLING)
                        try:
                            check(page, base)
                        finally:
                            page.close()
            finally:
                engine.close()

    @staticmethod
    def open_audit(page, base):
        page.goto(base + "/")
        page.wait_for_selector("#recent tbody tr")
        page.click('[data-view="audit"]')
        page.wait_for_selector("#audit-list tbody tr")
        page.evaluate("window.holdAudit = true")

    @staticmethod
    def release_audit(page):
        page.evaluate("window.releaseAudit()")
        page.wait_for_selector("#audit-list:not([aria-busy])")

    def check_audit_focus(self, page, base):
        self.open_audit(page, base)
        page.evaluate("window.pollNewAuditEvent()")
        page.wait_for_selector('body[data-audit-waiting="true"]')
        sort = page.get_by_role("button", name="Seq", exact=True)
        sort.focus()
        self.release_audit(page)
        self.assertTrue(sort.evaluate("node => node === document.activeElement"))

    def check_older_navigation(self, page, base):
        self.open_audit(page, base)
        seq = page.locator("#audit-list tbody tr:first-child td:first-child")
        latest = int(seq.inner_text())
        self.assertGreater(latest, 100, "Fixture must offer an older window")

        page.click("#older")
        page.wait_for_selector('body[data-audit-waiting="true"]')
        page.locator("#audit-search").focus()
        page.evaluate("window.pollNewAuditEvent()")
        page.wait_for_selector("#refresh:not([aria-busy])")
        self.release_audit(page)
        self.assertLessEqual(int(seq.inner_text()), latest - 100)

    def check_missing_last_report(self, page, base):
        page.add_init_script("window.omitLastReport = true")
        page.goto(base + "/")
        page.wait_for_selector("#recent tbody tr")
        page.click('[data-view="fleet"]')
        sort = page.get_by_role("button", name="Last report", exact=True)
        sort.click()
        sort.click()
        reports = page.locator('#fleet-list td[data-label="Last report"]')
        has_time = reports.evaluate_all(
            "cells => cells.map(cell => Boolean(cell.querySelector('time')))"
        )
        self.assertIn(True, has_time)
        self.assertIn(False, has_time)
        self.assertEqual(has_time, sorted(has_time, reverse=True))


if __name__ == "__main__":
    unittest.main()
