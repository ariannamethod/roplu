"""Check the packaged operator dashboard through its loopback HTTP interface."""

import unittest
from contextlib import closing
from html.parser import HTMLParser
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from xml.etree.ElementTree import Element, TreeBuilder

from roplu.state.db import Database
from roplu.api.gates import headers
from roplu.api.server import make_server


class Page(HTMLParser):
    """Build a small queryable tree from the dashboard's explicitly closed HTML."""

    void = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }

    def __init__(self) -> None:
        super().__init__()
        self.tree = TreeBuilder()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tree.start(tag, {k: v or "" for k, v in attrs})
        if tag in self.void:
            self.tree.end(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag not in self.void:
            self.tree.end(tag)

    def handle_data(self, data: str) -> None:
        self.tree.data(data)


class DashboardTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = self.enterContext(TemporaryDirectory())
        server = make_server(Database(Path(folder).resolve() / "state"), port=0)
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_address[0], "127.0.0.1")
        self.port = server.server_port
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)

    def get(self, path: str, mime: str, status: int = 200) -> str:
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=3)) as conn:
            conn.request("GET", path)
            with conn.getresponse() as response:
                self.assertEqual(response.status, status, path)
                self.assertEqual(response.headers.get_content_type(), mime)
                self.assertEqual(response.headers.get_content_charset(), "utf-8")
                for key, value in headers().items():
                    self.assertEqual(response.getheader(key), value, key)
                body = response.read().decode("utf-8")
                self.assertTrue(body.strip(), path)
                return body

    def page(self) -> Element:
        parser = Page()
        parser.feed(self.get("/", "text/html"))
        parser.close()
        return parser.tree.close()

    def test_bundled_assets_and_policy(self) -> None:
        page = self.page()
        scripts = [(e.get("type"), e.get("src")) for e in page.iter("script")]
        self.assertEqual(scripts, [(None, "/appearance.js"), ("module", "/app.js")])
        styles = [e.get("href") for e in page.findall(".//link[@rel='stylesheet']")]
        self.assertEqual(styles, ["/style.css"])
        for node in page.iter():
            self.assertNotEqual(node.tag, "style")
            self.assertFalse(
                any(k.startswith("on") or k == "style" for k in node.attrib)
            )
        self.get("/style.css", "text/css")
        self.get("/appearance.js", "text/javascript")
        self.get("/app.js", "text/javascript")
        self.get("/odd.js", "text/javascript")
        self.get("/odd.css", "text/css")
        self.assertEqual(page.find(".//link[@rel='icon']").get("href"), "/favicon.svg")
        self.get("/favicon.svg", "image/svg+xml")

    def test_only_public_asset_paths(self) -> None:
        for path in (
            "/index.html",
            "/static/",
            "/static/app.js",
            "/server.py",
            "/app.js.map",
            "/app.js?debug",
            "/missing.css",
        ):
            with self.subTest(path=path):
                self.get(path, "application/json", 404)

    def test_view_targets_and_status(self) -> None:
        page = self.page()
        ids = [node.attrib["id"] for node in page.iter() if "id" in node.attrib]
        self.assertEqual(len(ids), len(set(ids)))
        nodes = {e.attrib["id"]: e for e in page.iter() if "id" in e.attrib}
        self.assertEqual(nodes["connection"].get("role"), "status")
        self.assertEqual(nodes["error"].get("role"), "alert")
        self.assertIn("hidden", nodes["error"].attrib)
        self.assertIn("updated", nodes)
        groups = {
            "overview": ("capacity", "utilization", "recent", "holds"),
            "fleet": (
                "fleet-search",
                "fleet-filter",
                "kind-filter",
                "peer-filter",
                "show-jobs",
                "fleet-list",
            ),
            "workers": ("nodes-list", "workers-list", "resources-list"),
            "attempts": ("search", "filter", "history"),
            "audit": ("audit-search", "audit-filter", "audit-list", "older", "newer"),
            "recovery": ("recovery-search", "recovery-filter", "recovery-list"),
            "settings": ("config",),
        }
        self.assertCountEqual(
            [e.get("data-view") for e in page.findall(".//button[@data-view]")],
            groups.keys(),
        )
        for view, children in groups.items():
            for child in children:
                self.assertIn(nodes[child], list(nodes[view].iter()), child)

    def test_keyboard_controls_and_labels(self) -> None:
        page = self.page()
        nodes = {e.attrib["id"]: e for e in page.iter() if "id" in e.attrib}
        dialog = nodes["detail"]
        self.assertEqual(dialog.tag, "dialog")
        for key in ("close", "record"):
            self.assertIn(nodes[key], list(dialog.iter()))
        for key in ("close", "pause", "refresh"):
            self.assertEqual(nodes[key].tag, "button")
        for button in page.iter("button"):
            self.assertNotEqual(button.get("tabindex"), "-1")
            self.assertTrue(
                button.get("aria-label")
                or button.get("aria-labelledby")
                or "".join(button.itertext()).strip(),
                button.attrib,
            )
        self.assertEqual(nodes["search"].tag, "input")
        self.assertEqual(nodes["search"].get("type"), "search")
        self.assertEqual(nodes["filter"].tag, "select")
        for key in (
            "search",
            "filter",
            "fleet-search",
            "fleet-filter",
            "kind-filter",
            "peer-filter",
            "audit-search",
            "audit-filter",
            "recovery-search",
            "recovery-filter",
        ):
            control = nodes[key]
            labels = [
                label
                for label in page.iter("label")
                if label.get("for") == key or control in label.iter()
            ]
            self.assertTrue(
                control.get("aria-label")
                or control.get("aria-labelledby")
                or any("".join(label.itertext()).strip() for label in labels),
                key,
            )
        self.assertCountEqual(
            [e.get("value") for e in nodes["filter"].iter("option")],
            [
                "ALL",
                "ACTIVE",
                "HOLD",
                "RELEASED",
                "FAILED",
                "CANCELLED",
                "TIMEOUT",
                "UNKNOWN",
            ],
        )

    def test_read_only_settings_links(self) -> None:
        settings = self.page().find(".//section[@id='settings']")
        self.assertIsNotNone(settings)
        paths = {a.get("href") for a in settings.iter("a")}
        expected = {"/metrics", "/api/v1/events", "/api/v1/status", "/openapi.json"}
        self.assertEqual(paths, expected)
        for path in expected:
            with self.subTest(path=path):
                self.get(
                    path, "text/plain" if path == "/metrics" else "application/json"
                )

    def test_worker_review_has_a_keyboard_destination(self) -> None:
        page = self.page()
        button = page.find(".//section[@id='overview']//button[@id='worker-check']")
        self.assertEqual(button.get("aria-controls"), "workers")
        heading = page.find(".//section[@id='workers']/h1")
        self.assertEqual(heading.get("tabindex"), "-1")

    def test_console_filters_and_drill_down_controls(self) -> None:
        page = self.page()
        ids = {n.get("id") for n in page.iter()}
        for node in page.iter():
            for attribute in ("aria-controls", "aria-labelledby"):
                for name in node.get(attribute, "").split():
                    self.assertIn(name, ids)
        for view in ("fleet", "audit", "recovery"):
            section = page.find(f".//section[@id='{view}']")
            self.assertIn("hidden", section.attrib)
            self.assertEqual(section.find(".//input").get("type"), "search")
            self.assertIsNotNone(section.find(".//*[@role='status']"))
            self.assertIsNotNone(section.find(f".//button[@id='{view}-clear']"))
        self.assertEqual(
            page.find(".//button[@id='recovery-check']").get("aria-controls"),
            "recovery",
        )
        self.assertEqual(page.find(".//h1[@id='recovery-title']").get("tabindex"), "-1")
        self.assertEqual(page.find(".//*[@id='audit-error']").get("role"), "alert")
        for mode in ("platforms", "peers", "jobs"):
            target = page.find(f".//button[@id='show-{mode}']")
            self.assertEqual(target.get("aria-controls"), "fleet-list")
            self.assertEqual(
                target.get("aria-pressed"), "true" if mode == "platforms" else "false"
            )
        self.assertIsNone(page.find(".//form"))
