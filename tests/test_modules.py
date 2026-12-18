"""Check the public entry points, module catalog and the disposable worker package."""

import io
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest

from roplu import link_worker, providers
from roplu.provisioning.worker_bundle import PEER_FILES, add_worker_files

PACKAGE = Path(link_worker.__file__).resolve().parent


def test_module_map_covers_the_checkout():
    catalog = (PACKAGE.parents[1] / "docs/modules.md").read_text()
    for path in PACKAGE.rglob("*.py"):
        if path.name == "__init__.py" and path.parent != PACKAGE:
            continue
        assert f"](../src/roplu/{path.relative_to(PACKAGE).as_posix()})" in catalog
    assert {p.stem for p in PACKAGE.glob("*.py")} == {
        "__init__",
        "__main__",
        "cli",
        "admin",
        "link_worker",
        "platforms",
        "collect_inventory",
        "providers",
        "provider_chain",
    }


def test_drivers_are_in_the_provisioning_package():
    rows = providers.catalog()
    assert len(rows) == 33
    assert {row["adapter"] for row in rows} == set(providers.MODULES)
    folder = PACKAGE / "provisioning/drivers"
    for suffix in (*providers.MODULES, "island"):
        assert (folder / (suffix + ".py")).is_file()
    assert (
        providers.driver("aws-ec2", {"mode": "isolated-python"}).__name__
        == "roplu.provisioning.drivers.island"
    )


def test_staged_worker_imports_from_its_own_archive(tmp_path):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as bundle:
        add_worker_files(bundle, PACKAGE)
    stream.seek(0)
    with tarfile.open(fileobj=stream) as bundle:
        assert "roplu/execution/preflight.py" in bundle.getnames()
        assert "roplu/execution/doctor.py" not in bundle.getnames()
        assert len(set(PEER_FILES)) == len(bundle.getmembers())
        assert {m.name for m in bundle} == {f"roplu/{p}" for p in PEER_FILES}
        assert all(m.isfile() and "provisioning" not in m.name for m in bundle)
        bundle.extractall(tmp_path, filter="data")
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            """
import pathlib, sys
sys.path.insert(0, str(pathlib.Path.cwd()))
from roplu.link_worker import serve
from roplu.execution import docker
assert callable(serve)
assert pathlib.Path(docker.__file__).resolve().is_relative_to(pathlib.Path.cwd())
assert (pathlib.Path(docker.__file__).parents[1] / "worker.cjs").is_file()
assert not any(k.startswith("roplu.provisioning") for k in sys.modules)
""",
        ],
        cwd=tmp_path,
        check=True,
        timeout=20,
    )


def test_worker_excludes_unlisted_files_and_rejects_linked_packages(tmp_path):
    package = tmp_path.resolve() / "roplu"
    for relative in PEER_FILES:
        filename = package / relative
        filename.parent.mkdir(exist_ok=True, parents=True)
        filename.touch()
    (package / "workers" / "unreviewed.py").touch()
    with tarfile.open(fileobj=io.BytesIO(), mode="w") as bundle:
        add_worker_files(bundle, package)
        assert "roplu/workers/unreviewed.py" not in bundle.getnames()
    target = package / "workers"
    moved = target.rename(tmp_path / "other")
    target.symlink_to(moved, target_is_directory=True)
    with tarfile.open(fileobj=io.BytesIO(), mode="w") as bundle:
        with pytest.raises(ValueError, match="Expected a regular worker file"):
            add_worker_files(bundle, package)
