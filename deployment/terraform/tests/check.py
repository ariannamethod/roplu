"""Offline plan-only checks. Use a private copy so no plan, lock or state enters the tree."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MAC = {
    "node_id": "dev-mac",
    "max_slots": 2,
    "workers": [{"id": "node", "slots": ["test-1", "test-2"], "draining": False}],
}
DEBIAN = {
    "node_id": "debian-ci",
    "max_slots": 2,
    "workers": [
        {"id": "build", "slots": ["build-1"], "draining": False},
        {"id": "check", "slots": ["check-1"], "draining": False},
    ],
}


def manifest(host: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "roplu.fleet.v1",
        "backend": "local-docker",
        "profile": "node-test",
        **host,
        "workers": [{"draining": False, **worker} for worker in host["workers"]],
    }


def invalid_hosts() -> list[dict[str, Any]]:
    worker = MAC["workers"][0]
    return [
        {},
        {**MAC, "extra": True},
        {**MAC, "backend": "remote"},
        *[{**MAC, "node_id": value} for value in ("", "-node", "x" * 65, 3, None)],
        *[{**MAC, "max_slots": n} for n in (0, 65, 1, 2.5, "2", True, None)],
        {**MAC, "workers": []},
        {**MAC, "workers": {"0": worker}},
        {**MAC, "workers": [{"id": "node"}]},
        {**MAC, "workers": [{"slots": ["one"]}]},
        {**MAC, "workers": [{**worker, "extra": False}]},
        {**MAC, "workers": [{**worker, "id": "bad/id"}]},
        {**MAC, "workers": [{**worker, "id": 2}]},
        *[{**MAC, "workers": [{**worker, "draining": v}]} for v in (None, "false", 1)],
        *[
            {**MAC, "workers": [{**worker, "slots": slots}]}
            for slots in ([], ["x", "x"], ["a b"], [5], [None], {"0": "s"}, "s")
        ],
        {
            **MAC,
            "workers": [{"id": "a", "slots": ["x"]}, {"id": "b", "slots": ["x"]}],
        },
        {
            **MAC,
            "workers": [{"id": "a", "slots": ["x"]}, {"id": "a", "slots": ["y"]}],
        },
    ]


def check(tool: str, base: Path) -> None:
    from roplu.workers.fleet import load

    binary = shutil.which(tool)
    if binary is None:
        raise SystemExit(f"{tool} is required for this check")
    root = base / tool
    for source in ROOT.glob("*/*/*.tf"):
        target = root / source.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    plugins = root / "empty-plugins"
    plugins.mkdir()
    home = root / "home"
    home.mkdir()
    env = {
        "PATH": os.defpath,
        "HOME": str(home),
        "CHECKPOINT_DISABLE": "1",
        "TF_IN_AUTOMATION": "1",
    }

    def run(folder: Path, *args: str, reject: bool = False) -> str:
        result = subprocess.run(
            [binary, *args],
            cwd=folder,
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
        )
        if reject:
            if result.returncode == 1 and "Roplu" in result.stderr:
                return result.stderr
        elif result.returncode == 0:
            return result.stdout
        raise AssertionError(
            f"{tool} {args} in {folder.name}, exit {result.returncode}\n"
            f"{result.stdout}\n{result.stderr}"
        )

    def plan(
        folder: Path,
        inputs: dict[str, Any] | None = None,
        *,
        reject: bool = False,
    ) -> Any:
        options = []
        if inputs is not None:
            (folder / "case.tfvars.json").write_text(json.dumps(inputs))
            options.append("-var-file=case.tfvars.json")
        run(
            folder,
            "plan",
            "-refresh=false",
            "-input=false",
            "-no-color",
            "-out=inventory.tfplan",
            *options,
            reject=reject,
        )
        if reject:
            return None
        path = "inventory.tfplan"
        if tool == "tofu":
            path = f"-plan={path}"
        doc = json.loads(run(folder, "show", "-json", path))
        if doc.get("resource_changes") or doc["configuration"].get("provider_config"):
            raise AssertionError(
                "Inventory must remain provider-free and resource-free"
            )
        return doc["planned_values"]["outputs"]["roplu_fleet"]["value"]

    version = run(root, "version").splitlines()[0]
    run(root, "fmt", "-recursive", "-check")
    examples = root / "examples"
    mac = examples / "existing-mac"
    debian = examples / "existing-debian"
    multi = examples / "independent-hosts"
    module = root / "modules" / "fleet"
    for folder in (mac, debian, multi, module):
        run(
            folder,
            "init",
            "-backend=false",
            "-input=false",
            "-no-color",
            f"-plugin-dir={plugins}",
        )
        run(folder, "validate", "-no-color")

    scenarios = [
        (mac, None, manifest(MAC)),
        (debian, None, manifest(DEBIAN)),
        (multi, None, {h["node_id"]: manifest(h) for h in (MAC, DEBIAN)}),
    ]
    for limit in (1, 64):
        host = {
            "node_id": "1" + "x" * 63,
            "max_slots": limit,
            "workers": [{"id": "A.bc_1-2", "slots": [f"S{i}" for i in range(limit)]}],
        }
        scenarios.append((module, {"host": host}, manifest(host)))
    draining = {
        **MAC,
        "workers": [{"id": "node", "slots": ["s1"], "draining": True}],
    }
    scenarios.append((mac, {"host": draining}, manifest(draining)))
    independent = {"dev-mac": MAC, "debian-ci": {**draining, "node_id": "debian-ci"}}
    scenarios.append(
        (
            multi,
            {"hosts": independent},
            {key: manifest(value) for key, value in independent.items()},
        )
    )
    for folder, inputs, expected in scenarios:
        observed = plan(folder, inputs)
        if json.dumps(observed, sort_keys=True) != json.dumps(expected, sort_keys=True):
            raise AssertionError(f"Unexpected {folder.name} output: {observed}")
        for payload in observed.values() if folder == multi else [observed]:
            path = root / "fleet.json"
            path.write_text(json.dumps(payload))
            load(path)
    invalid = invalid_hosts()
    for number, host in enumerate(invalid):
        try:
            plan(module, {"host": host}, reject=True)
        except AssertionError as error:
            raise AssertionError(f"Invalid host case {number}, {host}") from error
    bad_groups = [{}, {"wrong-host": MAC}, {"dev-mac": {**MAC, "max_slots": 1}}]
    for group in bad_groups:
        plan(multi, {"hosts": group}, reject=True)
    print(
        f"{version} passed. {len(scenarios)} exact plan outputs, "
        f"{len(invalid) + len(bad_groups)} invalid inputs rejected."
    )


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT.parents[1] / "src"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tool", choices=["terraform", "tofu"])
    selected = parser.parse_args().tool
    with TemporaryDirectory(prefix="roplu-plans-") as directory:
        for tool in [selected] if selected else ["terraform", "tofu"]:
            check(tool, Path(directory))
