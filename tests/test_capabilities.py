"""Descriptive profiles and device observations confer no execution rights."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.registry import register
from roplu.execution.reservations import reserve

UNSUPPORTED = (
    "edge-relay",
    "edge-stateless",
    "managed-container",
    "persistent-node",
    "vm",
    "physical",
)


class CapabilityTests(unittest.TestCase):
    def test_transport_and_execution_flags(self) -> None:
        from roplu.workers.profiles import describe

        for kind in (*UNSUPPORTED, "local-docker"):
            with self.subTest(kind=kind):
                profile = json.loads(json.dumps(describe(kind)))
                self.assertEqual(profile["schema"], "roplu.capability.v1")
                self.assertEqual(profile["kind"], kind)
                self.assertIs(profile["transport_only"], kind == "edge-relay")
                self.assertIs(profile["local_node_test"], kind == "local-docker")
                self.assertIs(profile["supported"], kind == "local-docker")

    def test_unknown_kind_cannot_default_to_docker(self) -> None:
        from roplu.workers.profiles import describe

        for kind in ("", "docker", "local-docker ", "unknown", None):
            with self.subTest(kind=kind), self.assertRaises((TypeError, ValueError)):
                describe(kind)

    def test_invalid_observations(self) -> None:
        from roplu.workers.devices import DeviceObservation

        stamp = "2026-01-01T12:00:00Z"
        for fields in (
            ("../device", True, stamp, "OK"),
            ("d1", 1, stamp, "OK"),
            ("d1", False, "2026-01-01T12:00:00", "UNKNOWN"),
            ("d1", None, "invalid", "UNKNOWN"),
            ("d1", True, stamp, "READY"),
        ):
            with (
                self.subTest(fields=fields),
                self.assertRaises((TypeError, ValueError)),
            ):
                DeviceObservation(*fields)

    def test_observation_preserves_unknown_connectivity(self) -> None:
        from roplu.workers.devices import DeviceObservation

        fields = dict(
            device_id="d1",
            connected=None,
            observed_at="2026-01-01T12:00:00+02:00",
            health="UNKNOWN",
        )
        observation = DeviceObservation(**fields)
        self.assertEqual(
            json.loads(json.dumps(observation.to_dict())),
            {"schema": "roplu.device.v1", **fields},
        )


class CapabilityAdmissionTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(Path(folder.name).resolve() / "state")
        register(self.db, "node", "worker", "slot")

    def reserve_slot(self) -> str:
        return reserve(
            self.db,
            "task",
            "slot",
            "a" * 40,
            IMAGE,
            Config(self.db.home).limits(),
            "daemon",
        )

    def assert_rejected(self, backend: str, capabilities: object) -> None:
        with self.db.write() as conn:
            conn.execute(
                "UPDATE workers SET backend=?, capabilities=? WHERE id='worker'",
                (backend, json.dumps(capabilities)),
            )
        with self.assertRaises(ValueError):
            self.reserve_slot()
        with self.db.read() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM attempts").fetchone())
            self.assertIsNone(conn.execute("SELECT 1 FROM events").fetchone())

    def test_unsupported_backends_cannot_claim_node_test(self) -> None:
        for kind in UNSUPPORTED:
            with self.subTest(kind=kind):
                self.assert_rejected(kind, ["node-test"])

    def test_descriptive_records_cannot_replace_worker_capabilities(self) -> None:
        from roplu.workers.devices import DeviceObservation
        from roplu.workers.profiles import describe

        observation = DeviceObservation("d1", True, "2026-01-01T12:00:00Z", "OK")
        for record in (
            describe("edge-relay"),
            describe("local-docker"),
            observation.to_dict(),
        ):
            with self.subTest(record=record):
                self.assert_rejected("docker", record)
        with self.db.write() as conn:
            conn.execute(
                """UPDATE workers SET capabilities='["node-test"]' WHERE id='worker'"""
            )
        self.assertTrue(self.reserve_slot())
