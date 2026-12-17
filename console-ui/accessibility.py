"""Check the live controller with the same UI fixtures and CSP used by browser tests."""

from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright
from roplu.api import gates
from test_console_browser import controller

AXE = Path(__file__).parent / "node_modules/axe-core/axe.min.js"
SCREENS = {
    "overview": "#recent tbody tr",
    "fleet": "#fleet-list tbody tr",
    "workers": "#workers-list tbody tr",
    "attempts": "#history tbody tr",
    "audit": "#audit-list tbody tr",
    "recovery": "#recovery-list article",
    "settings": "#interval",
}

# Run axe only after the application has rendered. Its optional style probes
# are subject to the document policy. Never enable bypass_csp in this check.
AUDIT = """async () => {
  const {violations} = await axe.run(document, {resultTypes: ["violations"]});
  return violations.map(v => [v.id, v.nodes.map(n => n.target)]);
}"""


def audit(browser, base, width, theme, palette):
    page = browser.new_page(
        viewport={"width": width, "height": 960}, reduced_motion="reduce"
    )
    blocked = []

    def local_only(route):
        if route.request.method == "GET" and route.request.url.startswith(base + "/"):
            route.continue_()
        else:
            blocked.append((route.request.method, route.request.url))
            route.abort()

    try:
        page.route("**/*", local_only)
        response = page.goto(base + "/#settings")
        policy = response.headers["content-security-policy"]
        assert policy == gates.headers()["Content-Security-Policy"]
        assert "img-src 'self'" in policy.split("; ")
        page.wait_for_selector("#config dt")
        page.click("#pause")
        page.locator(f'label:has(input[name="theme"][value="{theme}"])').click()
        page.wait_for_selector(f'html[data-theme="{theme}"]')
        page.locator(f'label:has(input[name="palette"][value="{palette}"])').click()
        page.wait_for_selector(f'html[data-syd-palette="{palette}"]')
        page.evaluate(AXE.read_text(encoding="utf-8"))
        for name, ready in SCREENS.items():
            page.click(f'[data-view="{name}"]')
            page.wait_for_selector(ready)
            page.mouse.move(0, 0)
            page.keyboard.press("Escape")
            violations = page.evaluate(AUDIT)
            if violations:
                raise RuntimeError(f"{width}px {palette}/{theme} {name}: {violations}")
        assert not blocked, f"Unexpected requests: {blocked}"
        print(f"{width}px {palette}/{theme}: {len(SCREENS)} views passed", flush=True)
    finally:
        page.close()


if __name__ == "__main__":
    with (
        TemporaryDirectory() as tmp,
        controller(Path(tmp).resolve() / "state") as (base, _held),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch(
            channel="chrome", args=["--disable-background-networking"]
        )
        try:
            for palette in ("slate", "sand", "mono"):
                for width in (1440, 390):
                    for theme in ("light", "dark"):
                        audit(browser, base, width, theme, palette)
            print(
                "84 accessibility scans passed across 3 palettes, 2 modes and 2 widths."
            )
        finally:
            browser.close()
