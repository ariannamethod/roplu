"""Check the source inventory with no installed distribution or image registry."""

import hashlib
import json
import shutil
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.state.config import IMAGE
from roplu.provisioning.guest_agent import ASSETS
from tools.sbom import inventory

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "src/roplu/evidence/artifact_uri.py": "required",
    "src/roplu/worker.cjs": "required",
    "tests/compat/test_artifact_uri.py": "excluded",
    "tests/test_distribution.py": "excluded",
    "tools/verify_dist.py": "excluded",
}
BROWSER_FILES = {
    "src/roplu/static/odd.js": {
        "pkg:npm/%40floating-ui/core@1.8.0",
        "pkg:npm/%40floating-ui/dom@1.8.0",
        "pkg:npm/%40floating-ui/utils@0.2.12",
        "pkg:npm/%40odd/views@0.1.1",
    },
    "src/roplu/static/odd.css": {
        "pkg:npm/%40odd/views@0.1.1",
        "pkg:npm/%40syd/tokens@0.1.0",
    },
    "src/roplu/static/index.html": {
        "pkg:npm/%40odd/views@0.1.1",
        "pkg:npm/%40syd/react-icons@0.1.0",
    },
}
BROWSER_LIBRARIES = {
    "pkg:npm/%40floating-ui/core@1.8.0": ("@floating-ui/core", "1.8.0", "MIT"),
    "pkg:npm/%40floating-ui/dom@1.8.0": ("@floating-ui/dom", "1.8.0", "MIT"),
    "pkg:npm/%40floating-ui/utils@0.2.12": ("@floating-ui/utils", "0.2.12", "MIT"),
    "pkg:npm/%40odd/views@0.1.1": ("@odd/views", "0.1.1", "MIT"),
    "pkg:npm/%40syd/react-icons@0.1.0": ("@syd/react-icons", "0.1.0", "Apache-2.0"),
    "pkg:npm/%40syd/tokens@0.1.0": ("@syd/tokens", "0.1.0", "Apache-2.0"),
}


class SbomTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bom = inventory(ROOT)
        self.components = {c["bom-ref"]: c for c in self.bom["components"]}

    def test_project_and_runtime(self) -> None:
        with (ROOT / "pyproject.toml").open("rb") as metadata:
            project = tomllib.load(metadata)["project"]
        self.assertEqual(self.bom["bomFormat"], "CycloneDX")
        self.assertEqual(self.bom["specVersion"], "1.5")
        app = self.bom["metadata"]["component"]
        for key in ("name", "version", "description"):
            self.assertEqual(app[key], project[key])
        self.assertEqual(app["licenses"], [{"license": {"id": project["license"]}}])
        props = {p["name"]: p["value"] for p in app["properties"]}
        self.assertEqual(
            json.loads(props["roplu:python:dependencies"]), project["dependencies"]
        )
        self.assertEqual(
            props["roplu:python:requires-python"], project["requires-python"]
        )
        self.assertEqual(len(self.components), len(self.bom["components"]))
        (dependency,) = self.bom["dependencies"]
        self.assertEqual(dependency["ref"], app["bom-ref"])
        self.assertCountEqual(
            dependency["dependsOn"],
            [
                "Python",
                "Docker CLI",
                "Docker Engine",
                IMAGE,
                "src/roplu/evidence/artifact_uri.py",
                "src/roplu/worker.cjs",
                *BROWSER_FILES,
                *BROWSER_LIBRARIES,
            ],
        )
        for ref in dependency["dependsOn"]:
            self.assertEqual(self.components[ref]["scope"], "required")

    def test_shipped_bytes_and_upstream_credits(self) -> None:
        credits = (ROOT / "ATTRIBUTION.md").read_text(encoding="utf-8")
        for path, scope in FILES.items():
            with self.subTest(path=path):
                component = self.components[path]
                digest = hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
                self.assertEqual(
                    component["hashes"], [{"alg": "SHA-256", "content": digest}]
                )
                self.assertEqual(component["scope"], scope)
                self.assertEqual(
                    component["licenses"], [{"license": {"id": "Apache-2.0"}}]
                )
                if path.endswith("worker.cjs"):
                    continue
                (origin,) = component["pedigree"]["ancestors"]
                section = credits.split(f"## {origin['group']}\n")[1].split("\n## ")[0]
                self.assertIn(f"Commit `{origin['version']}`", section)
                original = origin["hashes"][0]["content"]
                self.assertIn(
                    f"|`{origin['name']}`|`{path}`|`{original}`|",
                    section.replace(" ", ""),
                )
                self.assertEqual(
                    original == digest, path == "src/roplu/evidence/artifact_uri.py"
                )

    def test_bundled_browser_files_and_libraries(self) -> None:
        for path, inputs in BROWSER_FILES.items():
            with self.subTest(path=path):
                component = self.components[path]
                self.assertEqual(component["type"], "file")
                digest = hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
                self.assertEqual(
                    component["hashes"], [{"alg": "SHA-256", "content": digest}]
                )
                self.assertEqual(
                    component["licenses"], [{"expression": "Apache-2.0 AND MIT"}]
                )
                self.assertCountEqual(
                    component["properties"],
                    [
                        {"name": "roplu:bundle:component", "value": ref}
                        for ref in inputs
                    ],
                )
        for ref, (name, version, license_id) in BROWSER_LIBRARIES.items():
            with self.subTest(ref=ref):
                component = self.components[ref]
                self.assertEqual(component["type"], "library")
                self.assertEqual(component["purl"], ref)
                self.assertEqual(component["name"], name)
                self.assertEqual(component["version"], version)
                self.assertEqual(
                    component["licenses"], [{"license": {"id": license_id}}]
                )

    def test_external_image_tracks_runtime_pin(self) -> None:
        container = self.components[IMAGE]
        self.assertEqual(container["type"], "container")
        self.assertNotIn("licenses", container)
        digest = IMAGE.split("@")[1]
        self.assertEqual(container["version"], digest)
        self.assertEqual(container["hashes"][0]["content"], digest.split(":")[1])
        (reference,) = container["externalReferences"]
        self.assertEqual(reference["type"], "distribution")
        self.assertTrue(reference["url"].endswith("/library/node/manifests/" + digest))
        self.assertEqual(self.bom["compositions"][0]["aggregate"], "incomplete")

    def test_optional_downloads_match_guest_pins(self) -> None:
        external = {
            ref: c for ref, c in self.components.items() if c["scope"] == "optional"
        }
        self.assertEqual(set(external), {"guest-agent/" + name for name in ASSETS})
        guide = (ROOT / "docs/guest-agent.md").read_text()
        for name, (url, sha, size) in ASSETS.items():
            c = external["guest-agent/" + name]
            self.assertEqual(c["hashes"], [{"alg": "SHA-256", "content": sha}])
            self.assertEqual(
                c["externalReferences"], [{"type": "distribution", "url": url}]
            )
            self.assertEqual(
                c["properties"], [{"name": "roplu:download:bytes", "value": str(size)}]
            )
            self.assertIn(url, guide)
            self.assertIn(sha, guide)
            self.assertIn(f"| {size} |", guide)

    def test_isolated_script_is_deterministic(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for path in (
                *FILES,
                *BROWSER_FILES,
                "src/roplu/static/odd.NOTICE.txt",
                "tools/sbom.py",
                "src/roplu/provisioning/guest_agent.py",
                "pyproject.toml",
                "deployment/worker.Dockerfile",
            ):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / path, root / path)
            outputs = []
            for name in ("first", "second"):
                target = root / f"{name}.cdx.json"
                subprocess.run(
                    [sys.executable, "-IS", "tools/sbom.py", target],
                    cwd=root,
                    check=True,
                    timeout=10,
                )
                outputs.append(target.read_bytes())
            self.assertEqual(*outputs)
            self.assertEqual(json.loads(outputs[0]), self.bom)
            self.assertNotIn(str(root).encode(), outputs[0])

    def test_new_runtime_dependencies_require_review(self) -> None:
        with TemporaryDirectory() as tmp:
            project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
            (Path(tmp) / "pyproject.toml").write_text(
                project.replace("dependencies = []", 'dependencies = ["example"]'),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "coverage"):
                inventory(Path(tmp))
