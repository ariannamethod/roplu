"""Validate isolated Terraform roots and run mocked plans, one locked provider at a time."""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
TARGETS = {
    "aws": ("hashicorp/aws", "6.28.0", "aws_instance"),
    "gcp": ("hashicorp/google", "7.15.0", "google_compute_instance"),
    "azure": ("hashicorp/azurerm", "4.57.0", "azurerm_linux_virtual_machine"),
    "oci": ("oracle/oci", "7.32.0", "oci_core_instance"),
}
TEST = "tests/host.tftest.hcl"
FLEET = "terraform/modules/fleet/main.tf"
MAX_BYTES = 1200 * 1024 * 1024


def archive_for(provider: str, version: str) -> tuple[str, str]:
    system = platform.system().lower()
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64"}.get(
        platform.machine().lower()
    )
    if system not in ("linux", "darwin") or not arch:
        raise SystemExit("Use Linux or macOS on ARM64 or AMD64.")
    binary = "terraform-provider-" + provider
    filename = f"{binary}_{version}_{system}_{arch}.zip"
    if provider == "oci":
        base = f"https://github.com/oracle/{binary}/releases/download/v{version}"
    else:
        base = f"https://releases.hashicorp.com/{binary}/{version}"
    return filename, f"{base}/{filename}"


def verify(archive: Path, lock: Path, address: str, version: str) -> None:
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    text = lock.read_text()
    if (
        re.findall(r'^provider "([^"]+)"', text, re.M)
        != ["registry.terraform.io/" + address]
        or re.findall(r'^  version\s+= "([^"]+)"', text, re.M) != [version]
        or f'"zh:{digest}"' not in text
    ):
        raise SystemExit(f"Archive or lock mismatch for {archive.name}")
    with ZipFile(archive) as package:
        total = archive.stat().st_size + sum(
            item.file_size for item in package.infolist()
        )
    if total > MAX_BYTES:
        raise SystemExit("Provider and archive exceed the disposable disk budget.")
    print(
        f"{archive.name} · SHA-256 verified · {total // 2**20} MiB with archive",
        flush=True,
    )


def check(name: str, terraform: str, archives: Path | None) -> None:
    address, version, resource = TARGETS[name]
    provider = address.split("/")[1]
    filename, url = archive_for(provider, version)
    with tempfile.TemporaryDirectory(prefix="roplu-mock-") as temp:
        base = Path(temp)
        root = base / "cloud" / (name + "-private-host")
        home = base / "home"
        home.mkdir()
        env = {
            "PATH": os.defpath,
            "HOME": str(home),
            "TMPDIR": str(base),
            "CHECKPOINT_DISABLE": "1",
            "TF_IN_AUTOMATION": "1",
            "AWS_EC2_METADATA_DISABLED": "true",
        }
        for relative in ("main.tf", ".terraform.lock.hcl", TEST):
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / root.name / relative, path)
        (base / FLEET).parent.mkdir(parents=True)
        shutil.copyfile(ROOT.parent / FLEET, base / FLEET)

        test = (root / TEST).read_text()
        runs = re.findall(r'^run "[^"]+" \{\n(.*?)^\}', test, re.M | re.S)
        if (
            not test.startswith(f'mock_provider "{provider}" {{}}\n')
            or len(runs) < 3
            or len(runs) != len(re.findall(r"^run\s+", test, re.M))
            or any(
                re.findall(r"^\s*command\s*=\s*(\w+)", run, re.M) != ["plan"]
                for run in runs
            )
        ):
            raise SystemExit(
                "Every case must use the local mock and explicit plan mode."
            )

        def run(*args: str, capture: bool = False) -> bytes:
            result = subprocess.run(
                [terraform, *args],
                cwd=root,
                env=env,
                stdout=subprocess.PIPE if capture else None,
                check=True,
                timeout=150,
            )
            return result.stdout or b""

        run("fmt", "-check", "-recursive")
        mirror = base / "mirror"
        folder = mirror / "registry.terraform.io" / address
        folder.mkdir(parents=True)
        archive = folder / filename
        if archives is None:
            subprocess.run(
                [
                    "curl",
                    "-q",
                    "--fail",
                    "--silent",
                    "--show-error",
                    "--location",
                    "--retry",
                    "2",
                    "--max-time",
                    "160",
                    "--max-filesize",
                    str(300 * 1024 * 1024),
                    "--proto",
                    "=https",
                    "--proto-redir",
                    "=https",
                    "--output",
                    str(archive),
                    url,
                ],
                env=env,
                check=True,
                timeout=350,
            )
        else:
            shutil.copyfile(archives / filename, archive)
        verify(archive, root / ".terraform.lock.hcl", address, version)
        run(
            "init",
            "-backend=false",
            "-input=false",
            "-lockfile=readonly",
            f"-plugin-dir={mirror}",
            "-no-color",
        )
        archive.unlink()
        run("validate", "-no-color")
        schema = json.loads(run("providers", "schema", "-json", capture=True))
        resources = schema["provider_schemas"]["registry.terraform.io/" + address][
            "resource_schemas"
        ]
        if resource not in resources:
            raise SystemExit(f"Provider schema missing {resource}")
        del schema, resources
        print(
            f"{name} · {resource} schema present · {len(runs)} mocked plans", flush=True
        )
        run("test", "-no-color", "-parallelism=1", f"-filter={TEST}")

        # The normal source keeps prevent_destroy. The disposable VM mode
        # adds exactly one isolated Terraform override to its private copy.
        override = ROOT / "session" / (name + "_override.tf")
        shutil.copyfile(override, root / "session_override.tf")
        print(f"{name} · disposable VM configuration", flush=True)
        run("fmt", "-check", "-recursive")
        run("validate", "-no-color")
        run("test", "-no-color", "-parallelism=1", f"-filter={TEST}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--download", action="store_true", help="Fetch pinned public release archives"
    )
    source.add_argument(
        "--archives", type=Path, help="Offline directory of native provider ZIPs"
    )
    parser.add_argument("--only", choices=TARGETS, help="Limit the check to one recipe")
    args = parser.parse_args()
    terraform = shutil.which("terraform")
    if not terraform:
        raise SystemExit("Install Terraform 1.14.8 for these checks.")
    for name in [args.only] if args.only else TARGETS:
        check(name, terraform, args.archives)


if __name__ == "__main__":
    main()
