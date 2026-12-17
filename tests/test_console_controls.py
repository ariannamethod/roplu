"""Opt-in local browser coverage for console preferences and table controls."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin

from roplu.api import gates
from roplu import platforms
from test_console_browser import controller


@unittest.skipUnless(os.getenv("ROPLU_CONSOLE_BROWSER"), "opt-in local browser check")
class ConsoleControlsTests(unittest.TestCase):
    def test_controls(self):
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
                for width in (1440, 390):
                    with self.subTest(browser=browser, width=width):
                        self.check_controls(engine, base, width)
            finally:
                engine.close()

    def check_controls(self, engine, base, width):
        page = engine.new_page(
            viewport={"width": width, "height": 960}, reduced_motion="reduce"
        )
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: (
                errors.append(message.text) if message.type == "error" else None
            ),
        )
        page.add_init_script("""(() => {
          window.cspViolations = [];
          document.addEventListener('securitypolicyviolation', event => {
            window.cspViolations.push(event.effectiveDirective + ': ' + event.blockedURI);
          });
          Object.defineProperty(navigator, 'clipboard', {
            value: {writeText: async text => {
              if (window.clipboardDenied) throw new Error('Clipboard unavailable');
              window.lastCopy = text;
            }}
          });
        })();""")

        def local_only(route):
            request = route.request
            if request.method != "GET" or not request.url.startswith(base + "/"):
                errors.append(f"Unexpected request: {request.method} {request.url}")
                route.abort()
            else:
                route.continue_()

        page.route("**/*", local_only)
        try:
            response = page.goto(base + "/")
            self.assertEqual(
                response.headers["content-security-policy"],
                gates.headers()["Content-Security-Policy"],
            )
            self.assertIn(
                "img-src 'self'",
                response.headers["content-security-policy"].split("; "),
            )
            page.wait_for_selector("#recent tbody button")
            self.check_preferences(page)
            self.check_endpoints(page, base)
            self.check_tooltip(page)
            self.check_fleet(page, base, width)
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth"), width
            )
            self.assertEqual(page.evaluate("window.cspViolations"), [])
            self.assertEqual(errors, [])
        finally:
            page.close()

    def check_preferences(self, page):
        page.click('[data-view="settings"]')
        page.wait_for_selector('html[data-syd-palette="slate"]')
        self.assertTrue(page.locator('[name="palette"][value="slate"]').is_checked())
        # Safari does not automatically focus a radio on a pointer click.
        page.locator('[name="palette"][value="slate"]').focus()
        # Native radio groups do not wrap at the ends on every platform.
        for direction, palette in [
            ("ArrowRight", "sand"),
            ("ArrowRight", "mono"),
            ("ArrowLeft", "sand"),
            ("ArrowLeft", "slate"),
        ]:
            page.keyboard.press(direction)
            page.wait_for_selector(f'html[data-syd-palette="{palette}"]')
            selected = page.locator(f'[name="palette"][value="{palette}"]')
            self.assertTrue(selected.is_checked())
            self.assertTrue(
                selected.evaluate("node => node === document.activeElement")
            )
        for palette in ("sand", "mono"):
            page.locator(f'label:has([name="palette"][value="{palette}"])').click()
            page.wait_for_selector(f'html[data-syd-palette="{palette}"]')
            self.assertEqual(page.evaluate("window.cspViolations"), [])
            page.reload()
            page.wait_for_selector(f'html[data-syd-palette="{palette}"]')
            page.click('[data-view="settings"]')
            self.assertTrue(
                page.locator(f'[name="palette"][value="{palette}"]').is_checked()
            )
        for theme in ("dark", "light", "system"):
            page.locator(f'label:has([name="theme"][value="{theme}"])').click()
            self.assertTrue(
                page.locator(f'[name="theme"][value="{theme}"]').is_checked()
            )
            if theme != "system":
                page.wait_for_selector(f'html[data-theme="{theme}"]')
        self.check_system_theme(page)
        self.check_accessibility_preferences(page)
        page.locator('label:has([name="theme"][value="dark"])').click()
        page.locator('label:has([name="density"][value="compact"])').click()
        page.wait_for_selector('html[data-theme="dark"][data-density="compact"]')
        for seconds in ("5", "10", "30", "60"):
            page.select_option("#interval", seconds)
            self.assertEqual(page.input_value("#interval"), seconds)
        self.assertEqual(page.evaluate("window.cspViolations"), [])
        page.reload()
        page.wait_for_selector('html[data-theme="dark"][data-density="compact"]')
        page.click('[data-view="settings"]')
        self.assertTrue(page.locator('[name="theme"][value="dark"]').is_checked())
        self.assertTrue(page.locator('[name="density"][value="compact"]').is_checked())
        self.assertTrue(page.locator('[name="palette"][value="mono"]').is_checked())
        self.assertEqual(page.input_value("#interval"), "60")
        page.click("#preferences-reset")
        self.assertTrue(page.locator('[name="theme"][value="light"]').is_checked())
        self.assertTrue(
            page.locator('[name="density"][value="comfortable"]').is_checked()
        )
        self.assertEqual(page.input_value("#interval"), "10")
        page.wait_for_selector('html[data-theme="light"][data-density="comfortable"]')
        page.wait_for_selector('html[data-syd-palette="slate"]')
        self.assertTrue(page.locator('[name="palette"][value="slate"]').is_checked())
        self.assertEqual(page.evaluate("window.cspViolations"), [])
        page.reload()
        page.wait_for_selector('html[data-syd-palette="slate"]')
        page.click('[data-view="settings"]')
        self.assertTrue(page.locator('[name="palette"][value="slate"]').is_checked())

    def check_system_theme(self, page):
        page.locator('label:has([name="theme"][value="system"])').click()
        colors = []
        for theme in ("light", "dark", "light"):
            page.emulate_media(color_scheme=theme)
            page.wait_for_selector(f'html[data-theme="{theme}"]')
            self.assertTrue(page.locator('[name="theme"][value="system"]').is_checked())
            colors.append(
                page.evaluate(
                    "getComputedStyle(document.documentElement).backgroundColor"
                )
            )
        self.assertNotEqual(colors[0], colors[1])
        self.assertEqual(colors[0], colors[2])
        for explicit, system in (("dark", "light"), ("light", "dark")):
            page.locator(f'label:has([name="theme"][value="{explicit}"])').click()
            page.emulate_media(color_scheme=system)
            page.evaluate(
                "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
            )
            self.assertEqual(page.locator("html").get_attribute("data-theme"), explicit)
            self.assertTrue(
                page.locator(f'[name="theme"][value="{explicit}"]').is_checked()
            )
        page.emulate_media(color_scheme="light")

    def check_accessibility_preferences(self, page):
        selected = page.locator('label:has([name="palette"]:checked) > span')
        page.emulate_media(reduced_motion="no-preference")
        page.emulate_media(reduced_motion="reduce")
        self.assertTrue(
            page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
        )
        self.assertTrue(
            selected.evaluate(
                "node => getComputedStyle(node).transitionDuration.split(',').every(value => parseFloat(value) === 0)"
            )
        )
        if os.environ["ROPLU_CONSOLE_BROWSER"] == "chrome":
            page.emulate_media(forced_colors="active")
            try:
                self.assertTrue(
                    page.evaluate("matchMedia('(forced-colors: active)').matches")
                )
                self.assertTrue(
                    selected.evaluate(
                        "node => getComputedStyle(node).textDecorationLine.includes('underline') && parseFloat(getComputedStyle(node).borderTopWidth) >= 2"
                    )
                )
                page.locator('[name="palette"]:checked').focus()
                page.keyboard.press("ArrowLeft")
                page.wait_for_selector('html[data-syd-palette="sand"]')
                self.assertTrue(
                    page.locator('[name="palette"][value="sand"]').is_checked()
                )
                page.keyboard.press("ArrowRight")
                page.wait_for_selector('html[data-syd-palette="mono"]')
            finally:
                page.emulate_media(forced_colors="none")

    def check_endpoints(self, page, base):
        rows = page.locator(".endpoints li")
        self.assertGreaterEqual(rows.count(), 4)
        for index in range(rows.count()):
            row = rows.nth(index)
            expected = urljoin(base + "/", row.locator("a").get_attribute("href"))
            self.assertTrue(expected.startswith(base + "/"))
            page.evaluate("window.lastCopy = null")
            row.locator("button").click()
            page.wait_for_function(
                "expected => window.lastCopy === expected", arg=expected
            )
        row = rows.first
        expected = urljoin(base + "/", row.locator("a").get_attribute("href"))
        page.evaluate("window.clipboardDenied = true; window.lastCopy = null")
        row.locator("button").click()
        page.wait_for_function(
            """expected => window.getSelection()?.toString() === expected ||
            [...document.querySelectorAll('.endpoints input, .endpoints textarea')]
              .some(node => node.getClientRects().length && node.value === expected)""",
            arg=expected,
        )
        self.assertIsNone(page.evaluate("window.lastCopy"))
        page.evaluate("window.clipboardDenied = false")

    def check_tooltip(self, page):
        refresh = page.locator("#refresh")
        refresh.focus()
        page.wait_for_selector('[role="tooltip"]:not([hidden])')
        self.assertTrue(refresh.evaluate("node => node === document.activeElement"))
        page.keyboard.press("Escape")
        page.wait_for_selector('[role="tooltip"]:not([hidden])', state="hidden")
        self.assertTrue(refresh.evaluate("node => node === document.activeElement"))
        page.locator('[data-view="settings"]').focus()
        refresh.hover()
        page.wait_for_selector('[role="tooltip"]:not([hidden])')
        page.keyboard.press("Escape")
        page.wait_for_selector('[role="tooltip"]:not([hidden])', state="hidden")
        page.mouse.move(0, 0)

    @staticmethod
    def fleet_names(page):
        return page.locator("#fleet-list tbody tr td:first-child").evaluate_all(
            """cells => cells.map(cell => {
              const copy = cell.cloneNode(true);
              copy.querySelectorAll('small').forEach(node => node.remove());
              return copy.textContent.trim();
            })"""
        )

    def check_fleet(self, page, base, width):
        page.click('[data-view="fleet"]')
        page.wait_for_selector("#fleet-list tbody tr")
        page.locator("#fleet .table-page-size select").select_option("10")
        expected = page.evaluate(
            """labels => labels.sort(
              new Intl.Collator(undefined, {numeric: true, sensitivity: 'base'}).compare
            )""",
            [item[0] for item in platforms.CATALOG.values()],
        )
        self.assertGreater(len(expected), 20, "Fixture must exercise multiple pages")
        if width > 960:
            first_sort = page.locator("#fleet .table-sort-button").first
            first_sort.focus()
            page.keyboard.press("Enter")
            self.assertTrue(
                first_sort.evaluate("node => node === document.activeElement")
            )
            self.assertEqual(
                page.locator("#fleet-list th").first.get_attribute("aria-sort"),
                "ascending",
            )
        else:
            mobile_sort = page.locator("#fleet .table-mobile-sort select")
            self.assertTrue(mobile_sort.is_visible())
            options = mobile_sort.locator("option").evaluate_all(
                "items => items.map(item => ({value: item.value, text: item.textContent}))"
            )
            platform_options = [
                option
                for option in options
                if "platform" in option["text"].casefold()
                and "desc" not in option["text"].casefold()
                and "z–a" not in option["text"].casefold()
                and "z-a" not in option["text"].casefold()
            ]
            self.assertTrue(platform_options, "Mobile sorting must expose Platform")
            mobile_sort.select_option(platform_options[0]["value"])
        self.assertEqual(self.fleet_names(page), expected[:10])
        page.locator('#fleet [data-table-focus="page-next"]').click()
        self.assertEqual(self.fleet_names(page), expected[10:20])
        page.fill("#fleet-search", "azure")
        self.assertEqual(
            self.fleet_names(page),
            [name for name in expected if "azure" in name.casefold()],
        )
        page.fill("#fleet-search", "")
        self.assertEqual(self.fleet_names(page), expected[:10])
        with page.expect_response(base + "/api/v1/status") as response:
            page.click("#refresh")
        self.assertEqual(response.value.status, 200)
        page.wait_for_selector('#refresh:not([aria-busy="true"])')
        self.assertEqual(self.fleet_names(page), expected[:10])
        self.assertEqual(
            page.locator("#fleet .table-page-size select").input_value(), "10"
        )


if __name__ == "__main__":
    unittest.main()
