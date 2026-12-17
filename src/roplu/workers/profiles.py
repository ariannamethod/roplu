"""Static capability descriptions independent of worker registration and admission."""

import re
from dataclasses import dataclass
from typing import Protocol

_KINDS = frozenset(
    {
        "edge-relay",
        "edge-stateless",
        "managed-container",
        "persistent-node",
        "vm",
        "physical",
        "local-docker",
    }
)


def describe(kind: str) -> dict[str, str | bool]:
    """Describe a known profile without probing for capacity or changing state."""
    if type(kind) is not str or kind not in _KINDS:
        raise ValueError("unknown capability kind")
    local = kind == "local-docker"
    return {
        "schema": "roplu.capability.v1",
        "kind": kind,
        "transport_only": kind == "edge-relay",
        "local_node_test": local,
        "supported": local,
    }


@dataclass(frozen=True, slots=True)
class DigestReference:
    """One content identifier without a location, payload or command."""

    digest: str

    def __post_init__(self) -> None:
        if type(self.digest) is not str or not re.fullmatch(
            r"sha256:[0-9a-f]{64}", self.digest
        ):
            raise ValueError("expected a lowercase SHA-256 reference")


class Relay(Protocol):
    """Transport contract only. Roplu supplies no relay implementation."""

    def send_reference(self, reference: DigestReference) -> None: ...
