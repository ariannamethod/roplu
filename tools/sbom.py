"""Write a CycloneDX 1.5 source and runtime inventory from a Roplu source tree."""

import argparse
import ast
import hashlib
import json
import re
import tomllib
from pathlib import Path
from urllib.parse import quote

# Upstream bytes are identified separately from the files shipped by Roplu.
BERNSTEIN = "c4d47fd85c637ec1714103cd5809a290700dad66"
SOURCES = {
    "src/roplu/evidence/artifact_uri.py": (
        "Bernstein",
        BERNSTEIN,
        "src/bernstein/core/lineage/artifact_uri.py",
        "1702425a81786671d5fc6f7299f2a557c776ce4647ec049cd77ee03260bd604c",
    ),
    "tests/compat/test_artifact_uri.py": (
        "Bernstein",
        BERNSTEIN,
        "tests/unit/lineage/test_artifact_uri.py",
        "b4b42202aa7a6d54ab9c00e3caa25f1b894364d00841ac5aeb78773bb1a51d10",
    ),
    "tests/test_distribution.py": (
        "Yople",
        "ceae04e66ee1ec12a94dc10f4b7b044db0b84935",
        "tests/test_ci_archive.py",
        "726f6ba71252d0d2ca6459baf09b5c8edb7b054bc72cebd651f02fbce0579b13",
    ),
    "tools/verify_dist.py": (
        "Yople",
        "ceae04e66ee1ec12a94dc10f4b7b044db0b84935",
        "scripts/verify_dist.py",
        "dbcb279df2fc8901966e41796145bd9e440fab58e1ff5a3c0cb095eb21f58e7c",
    ),
}
BROWSER_NOTICE = "src/roplu/static/odd.NOTICE.txt"
BROWSER_BUNDLES = {
    "src/roplu/static/odd.js": (
        (
            "@odd/views",
            "@floating-ui/dom",
            "@floating-ui/core",
            "@floating-ui/utils",
        ),
        ("Apache-2.0",),
    ),
    "src/roplu/static/odd.css": (("@odd/views", "@syd/tokens"), ()),
    "src/roplu/static/index.html": (
        ("@odd/views", "@syd/react-icons"),
        # Roplu template and the original Phosphor SVG paths.
        ("Apache-2.0", "MIT"),
    ),
}


def hashes(digest: str) -> list[dict[str, str]]:
    return [{"alg": "SHA-256", "content": digest}]


def licenses(*ids: str) -> list[dict]:
    unique = sorted(set(ids))
    if len(unique) == 1:
        return [{"license": {"id": unique[0]}}]
    return [{"expression": " AND ".join(unique)}]


def source(root: Path, path: str, *license_ids: str) -> dict:
    file: dict[str, object] = {
        "type": "file",
        "bom-ref": path,
        "name": path,
        "scope": "required" if path.startswith("src/") else "excluded",
        "hashes": hashes(hashlib.sha256((root / path).read_bytes()).hexdigest()),
        "licenses": licenses(*(license_ids or ("Apache-2.0",))),
    }
    if path in SOURCES:
        project, commit, original, digest = SOURCES[path]
        ancestor = {
            "type": "file",
            "group": project,
            "name": original,
            "version": commit,
            "hashes": hashes(digest),
            "licenses": file["licenses"],
        }
        file["pedigree"] = {"ancestors": [ancestor]}
    return file


def browser_components(root: Path) -> list[dict]:
    """Read versions and primary licenses from the shipped build notice."""
    notice = (root / BROWSER_NOTICE).read_text(encoding="utf-8")
    packages = {}
    expected = {name for names, _ in BROWSER_BUNDLES.values() for name in names}
    for name, version, title, second_line in re.findall(
        r"^(@[a-z0-9-]+/[a-z0-9-]+)@(\S+)\n\n([^\n]+)\n([^\n]*)", notice, re.MULTILINE
    ):
        if name not in expected or name in packages:
            raise ValueError(f"Review SBOM coverage for browser package {name}")
        if title == "MIT License":
            license_id = "MIT"
        elif title == "Apache License" and second_line.strip().startswith(
            "Version 2.0,"
        ):
            license_id = "Apache-2.0"
        else:
            raise ValueError(f"Review SBOM coverage for the license of {name}")
        ref = f"pkg:npm/%40{name[1:]}@{quote(version, safe='')}"
        packages[name] = (ref, version, license_id)
    if packages.keys() != expected:
        raise ValueError("Review SBOM coverage for missing browser packages")

    files = []
    for path, (names, additional_licenses) in BROWSER_BUNDLES.items():
        asset = source(
            root, path, *additional_licenses, *(packages[name][2] for name in names)
        )
        asset["properties"] = [
            {"name": "roplu:bundle:component", "value": packages[name][0]}
            for name in names
        ]
        files.append(asset)
    return files + [
        {
            "type": "library",
            "bom-ref": ref,
            "purl": ref,
            "name": name,
            "version": version,
            "scope": "required",
            "licenses": licenses(license_id),
        }
        for name, (ref, version, license_id) in sorted(packages.items())
    ]


def node_image(root: Path) -> dict:
    recipe = (root / "deployment/worker.Dockerfile").read_text(encoding="utf-8")
    match = re.search(r"^FROM (node@sha256:([0-9a-f]{64}))$", recipe, re.MULTILINE)
    if not match:
        raise ValueError("Expected a digest-pinned Node image")
    image, digest = match.groups()
    return {
        "type": "container",
        "bom-ref": image,
        "name": "node",
        "version": f"sha256:{digest}",
        "scope": "required",
        "description": (
            "External worker image. Layers, OS packages and their licenses "
            "are outside this inventory."
        ),
        "hashes": hashes(digest),
        "externalReferences": [
            {
                "type": "distribution",
                "url": f"https://registry-1.docker.io/v2/library/node/manifests/sha256:{digest}",
            }
        ],
    }


def guest_downloads(root: Path) -> list[dict]:
    """Read the guest pins without importing the workload or fetching any files."""
    source_path = root / "src/roplu/provisioning/guest_agent.py"
    (node,) = (
        stmt.value
        for stmt in ast.parse(source_path.read_bytes()).body
        if isinstance(stmt, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "ASSETS" for t in stmt.targets)
    )
    pins = ast.literal_eval(node)
    if set(pins) != {"model.gguf", "llama.tar.gz", "gomp.deb"}:
        raise ValueError("Review SBOM coverage after guest download changes")
    rows = []
    for name, (url, sha, size) in sorted(pins.items()):
        if (
            not url.startswith("https://")
            or not re.fullmatch("[a-f0-9]{64}", sha)
            or type(size) is not int
            or size <= 0
        ):
            raise ValueError("Invalid guest asset pin")
        rows.append(
            {
                "type": "file",
                "bom-ref": "guest-agent/" + name,
                "name": url.rsplit("/", 1)[-1],
                "scope": "optional",
                "description": "External download for the synthetic guest-agent recovery drill. No payload is bundled.",
                "hashes": hashes(sha),
                "properties": [{"name": "roplu:download:bytes", "value": str(size)}],
                "externalReferences": [{"type": "distribution", "url": url}],
            }
        )
    return rows


def inventory(root: Path) -> dict:
    with (root / "pyproject.toml").open("rb") as metadata:
        project = tomllib.load(metadata)["project"]
    if project["dependencies"] != [] or project["license"] != "Apache-2.0":
        raise ValueError("Review SBOM coverage after dependency or license changes")
    app = {
        "type": "application",
        "bom-ref": project["name"],
        "name": project["name"],
        "version": project["version"],
        "description": project["description"],
        "licenses": [{"license": {"id": project["license"]}}],
        "properties": [
            {"name": "roplu:python:dependencies", "value": "[]"},
            {
                "name": "roplu:python:requires-python",
                "value": project["requires-python"],
            },
        ],
    }
    components = [source(root, path) for path in (*SOURCES, "src/roplu/worker.cjs")]
    components.extend(browser_components(root))
    for name, requirement in (
        ("Python", f"{project['requires-python']} on POSIX with SQLite and fcntl"),
        ("Docker CLI", "Required to run tests"),
        ("Docker Engine", "Local Unix socket and a cached Linux worker image"),
    ):
        components.append(
            {
                "type": "application",
                "bom-ref": name,
                "name": name,
                "scope": "required",
                "description": f"External host requirement. {requirement}",
            }
        )
    components.append(node_image(root))
    components.extend(guest_downloads(root))
    runtime = [c["bom-ref"] for c in components if c["scope"] == "required"]
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "component": app,
            "properties": [
                {
                    "name": "roplu:coverage",
                    "value": (
                        "Vendored files, bundled worker, generated browser assets, bundled "
                        "browser libraries, external runtime requirements and optional guest downloads. Tests and "
                        "packaging files are excluded from runtime. Build tools and "
                        "transitive host and image components are outside scope."
                    ),
                }
            ],
        },
        "components": components,
        "dependencies": [{"ref": app["bom-ref"], "dependsOn": runtime}],
        "compositions": [{"aggregate": "incomplete", "dependencies": runtime}],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    target = parser.parse_args().output
    if not target.is_absolute() or not target.name.endswith(".cdx.json"):
        parser.error("Expected an absolute path ending in .cdx.json")
    data = json.dumps(inventory(Path.cwd()), indent=2, sort_keys=True)
    with target.open("xb") as stream:
        stream.write((data + "\n").encode("utf-8"))
