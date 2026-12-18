"""The files needed to serve the fixed SSH peer protocol on a disposable host."""

from pathlib import Path
from tarfile import TarFile

# Use a closed list. A new module beside the controller must never become part
# of a remote upload just because somebody added a Python file to the checkout.
PEER_FILES = (
    "__init__.py",
    "api/__init__.py",
    "api/views.py",
    "collect_inventory.py",
    "evidence/__init__.py",
    "evidence/artifacts.py",
    "evidence/records.py",
    "execution/__init__.py",
    "execution/attempts.py",
    "execution/backend.py",
    "execution/docker.py",
    "execution/local_engine.py",
    "execution/preflight.py",
    "execution/recovery.py",
    "execution/reservations.py",
    "execution/restart.py",
    "execution/runner.py",
    "execution/withdrawal.py",
    "execution/workload.py",
    "link_worker.py",
    "platforms.py",
    "state/__init__.py",
    "state/config.py",
    "state/db.py",
    "state/documents.py",
    "state/locking.py",
    "state/worker.toml",
    "worker.cjs",
    "workers/__init__.py",
    "workers/health.py",
    "workers/inventory.py",
    "workers/peers.py",
    "workers/planning.py",
    "workers/registry.py",
)


def add_worker_files(archive: TarFile, package: Path) -> None:
    """Preserve package-relative paths and reject links at any depth."""
    for relative in PEER_FILES:
        path = package / relative
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"Expected a regular worker file at {relative}")
        archive.add(path, arcname=f"roplu/{relative}", recursive=False)
