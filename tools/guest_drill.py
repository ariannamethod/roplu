"""Operator bridge to an isolated Bernstein 4.0.0 recovery board.

No provider dispatch, independent acceptance or production queue writes here.
Use roplu.providers for each separately reviewed launch and cleanup.
"""

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import sys

try:
    import bernstein
    from bernstein.core.evidence.run_artifacts import (
        ArtifactPayload,
        latest_versions,
        post_run_artifact,
        verify_run_artifacts,
    )
    from bernstein.core.server.server_models import TaskCreate
    from bernstein.core.tasks.lifecycle import transition_task
    from bernstein.core.tasks.models import TaskStatus, Task
    from bernstein.core.tasks.task_store import TaskStore
    from bernstein_org_kit.compiler import compile_workflow
    from bernstein_org_kit.kit import init_workspace
except ModuleNotFoundError as exc:
    # The read-only evidence checks can also run without the optional board SDK.
    if __name__ == "__main__" or exc.name not in (
        "bernstein",
        "bernstein_org_kit",
        "bernstein_role_pack",
    ):
        raise
    bernstein = None
from roplu.provisioning import (
    guest_agent,
    guest as provider_guest,
    workflow as provider_workflow,
)
from roplu.state import locking
from roplu import provider_chain, providers
from roplu.provisioning.drivers import island as provider_island
from roplu.integrations import workflow
from roplu.state.documents import load_object
from roplu.provisioning.core import Context, NAME, digest, write
from roplu.evidence.records import canonical

CLOUDS = ("aws-ec2", "gcp-compute", "oci")
STAGES = guest_agent.STAGES
GRAPH = "disaster-recovery-drill"
RETIRED = {
    "aws-ec2": ("live", "vpc", "subnet", "volume", "interface", "gateway"),
    "gcp-compute": ("vm", "disk", "https", "out", "in", "sub", "net", "ephemeral_ipv4"),
    "oci": ("live", "boot", "history", "network", "subnet"),
}


def require(condition):
    if not condition:
        raise ValueError("drill state mismatch")


def load(path):
    return load_object(path, 4 << 20)


def retain(path, value):
    data = canonical(value)
    require(not path.is_symlink())
    if path.exists():
        require(path.read_bytes() == data)
    else:
        write(path, data)


class Drill:
    def __init__(self, home, reference, sha):
        require(bernstein is not None and bernstein.__version__ == "4.0.0")
        self.home = home
        self.ref = reference
        self.pin = sha
        self.sdd = home / ".sdd"
        ref = load_object(reference, 1 << 20, expected_sha256=sha)
        require(ref["id"] == GRAPH and ref["mode"] == "reference-only")
        self.st = TaskStore(home / "drill-open.jsonl", home / "drill-archive.jsonl")
        self.st.replay_jsonl()

    async def init(self):
        init_workspace(self.home, preset="minimal")
        plan = compile_workflow(GRAPH, workspace=self.home)
        require(plan["plan_hash"] == load(self.ref)["plan_hash"])
        require(
            plan["execution_order"]
            == [*STAGES, "verify-secrets-and-boundaries", "dr-readiness-receipt"]
        )
        retain(self.home / "compiled.json", plan)
        write(self.home / ".seal", os.urandom(32))
        ids = {}
        for row in plan["stages"]:
            stage = row["id"]
            req = TaskCreate(
                title="Roplu guest trial · " + stage,
                role=row["role"],
                description="Synthetic private exercise. Keep independent acceptance and production decisions separate.",
                depends_on=[ids[d] for d in row["depends_on"]],
            )
            ids[stage] = (await self.st.create(req)).id
        await self.st.flush_buffer()
        retain(self.home / "ids.json", ids)
        return ids

    def file(self, name, n):
        return self.home / f"{name}{n}.json"

    def task(self, n):
        mapping = load(self.home / "ids.json")
        row = load(self.home / "compiled.json")["stages"][n]
        t = self.st.get_task(mapping[STAGES[n]])
        require(t is not None and t.role == row["role"] and row["id"] == STAGES[n])
        require(t.depends_on == [mapping[d] for d in row["depends_on"]])
        return t

    def inputs(self, n, *, failing=False):
        t = self.task(n)
        require(t.status == TaskStatus.IN_PROGRESS)
        capture = load(self.file("task", n))
        require(
            capture["id"] == t.id
            and capture["version"] == t.version
            and capture["role"] == t.role
        )
        # Replay clears transient holders. Verify the persisted claim as well.
        latest = next(
            json.loads(line)
            for line in reversed(
                (self.home / "drill-open.jsonl").read_text().splitlines()
            )
            if json.loads(line).get("id") == t.id
        )
        require(
            Task.from_dict(latest).claimed_by_session
            == capture["claimed_by_session"]
            == "roplu-guest-trial-" + CLOUDS[n]
        )
        if failing:
            original = "Roplu guest trial · " + STAGES[n]
            allowed_titles = {original}
            if (
                CLOUDS[n] == "oci"
                and load(self.file("plan", n))["agent"]["address"] == "ephemeral-ipv4"
            ):
                allowed_titles.add(original + " · separate outbound route")
            require(
                capture["title"] == t.title
                and t.title in allowed_titles
                and capture["depends_on"] == t.depends_on
                and capture["claimed_at"] is not None
                and capture["result_summary"] is None
                and capture["terminal_reason"] is None
                and all(
                    canonical(capture[k]) == canonical(latest[k])
                    for k in (
                        "id",
                        "title",
                        "role",
                        "depends_on",
                        "version",
                        "status",
                        "claimed_at",
                        "result_summary",
                        "terminal_reason",
                    )
                )
            )
        return dict(
            reference=self.ref,
            expected_sha256=self.pin,
            plan=load(self.home / "compiled.json"),
            stage_id=STAGES[n],
            accepted=set(STAGES[:n]),
            task=capture,
            version=bernstein.__version__,
        )

    def seal(self):
        path = self.home / ".seal"
        require(
            not path.is_symlink() and path.is_file() and not path.stat().st_mode & 0o077
        )
        key = path.read_bytes()
        require(len(key) == 32)
        return key

    def _sealed(self, count, *, pending=False):
        items = []
        for i in range(count):
            t = self.task(i)
            require(
                t.status
                == (
                    TaskStatus.IN_PROGRESS
                    if pending and i == count - 1
                    else TaskStatus.DONE
                )
            )
            checks = verify_run_artifacts(self.sdd, t.id, hmac_key=self.seal())
            require(checks and all(c.ok for c in checks))
            receipt = load(self.file("receipt", i))
            require(NAME.fullmatch(receipt["run"]) and receipt["platform"] == CLOUDS[i])
            key = "provider-" + receipt["run"]
            head = latest_versions(self.sdd, t.id)[key].to_dict()
            path = self.file("report", i)
            pin = head["content_hash"].removeprefix("sha256:")
            require(digest(path.read_bytes()) == pin)
            body = json.loads(load(path)["body"])
            require(
                body["receipt"] == receipt
                and body["assignment"]["task_id"] == t.id
                and body["assignment"]["stage"] == STAGES[i]
            )
            require(receipt["execution"]["profile"] == "guest-agent")
            items.append((path, pin))
        return items

    def checked(self, count, *, pending=False):
        items = self._sealed(count, pending=pending)
        if items:
            return provider_chain.verify(
                self.ref, self.pin, load(self.home / "compiled.json"), items
            )
        return None

    async def plan(self, n, config):
        self.checked(n)
        t = self.task(n)
        if t.status == TaskStatus.OPEN:
            actor = "roplu-guest-trial-" + CLOUDS[n]
            task = await self.st.claim_by_id(
                t.id,
                expected_version=t.version,
                agent_role=t.role,
                claimed_by_session=actor,
            )
            require(
                task.status == TaskStatus.CLAIMED and task.claimed_by_session == actor
            )
            transition_task(
                task,
                TaskStatus.IN_PROGRESS,
                actor=actor,
                reason="Prepare a bounded in-guest recovery stage",
            )
            await self.st.update(task.id, role=None, priority=None)
            await self.st.flush_buffer()
            retain(self.file("task", n), task.to_dict())
        inputs = self.inputs(n)
        src = self.file("mission", n)
        challenge = load(src)["challenge"] if src.exists() else secrets.token_hex(8)
        job = dict(stage=STAGES[n], challenge=challenge)
        if n:
            job["prior"] = json.loads(load(self.file("report", n - 1))["body"])[
                "output"
            ]
        retain(src, job)
        assignment = workflow.prepare_assignment(
            **inputs, input_revision="sha256:" + digest(canonical(job))
        )
        require(config.get("mode") == "guest-agent" and config.get("output") == "json")
        plan, _ = providers.prepare(CLOUDS[n], config, src, 540, t.id, assignment)
        retain(self.file("assignment", n), assignment)
        retain(self.file("plan", n), plan)
        return dict(plan=plan, approve=digest(canonical(plan)))

    def record(self, n, run, approved):
        require(NAME.fullmatch(run))
        self.checked(n)
        inputs = self.inputs(n)
        plan = load(self.file("plan", n))
        directory = self.home / "runs" / run
        c = Context.read(directory)
        require(
            c.plan == plan
            and digest(canonical(plan)) == approved
            and c.platform == CLOUDS[n]
        )
        require(
            c.config.get("mode") == "guest-agent" and c.state.get("guest") == "PASS"
        )
        require(c.state.get("remaining") and not any(c.state["remaining"].values()))
        require(c.test.read_bytes() == self.file("mission", n).read_bytes())
        envelope = provider_workflow.report(
            directory,
            **inputs,
            assignment=load(self.file("assignment", n)),
            expected_run=run,
            reviewed_plan_sha256=approved,
        )
        tid = inputs["task"]["id"]
        key = envelope["key"]
        retain(self.file("receipt", n), c.receipt())
        retain(self.file("report", n), envelope["content"])
        if key not in latest_versions(self.sdd, tid):
            post_run_artifact(
                sdd_dir=self.sdd,
                task_id=tid,
                key=key,
                payload=ArtifactPayload.report(envelope["content"]["body"]),
                actor=inputs["task"]["claimed_by_session"],
                hmac_key=self.seal(),
            )
        return self.checked(n + 1, pending=True)

    async def finish(self, n, pin):
        chain = self.checked(n + 1, pending=True)
        require(chain["steps"][-1]["report_sha256"] == pin)
        await self.st.complete(
            self.task(n).id,
            "Guest drill evidence sha256:"
            + pin
            + ". Handoff only. No production acceptance.",
        )
        await self.st.flush_buffer()
        return self.checked(n + 1)

    def _failed_receipt(self, n, run, approved, inputs):
        """Check a negative result against the original board, without dispatch."""
        require(NAME.fullmatch(run))
        plan = load(self.file("plan", n))
        platform = CLOUDS[n]
        tid = inputs["task"]["id"]
        require(
            digest(canonical(plan)) == approved
            and plan["schema"] == "roplu.provider-plan.v1"
            and plan["platform"] == platform
            and plan["key"] == tid
            and plan["kind"] == "mission"
            and plan["timeout"] == 540
            and plan["output"] == "provider-visible-json"
            and plan["execution"] == {"scope": "provider", "profile": "guest-agent"}
            and re.fullmatch("[a-f0-9]{64}", plan["agent"]["agent_sha256"])
        )
        runs = self.home / "runs"
        pointer = runs / (digest(canonical(dict(platform=platform, key=tid))) + ".run")
        require(
            not runs.is_symlink()
            and not pointer.is_symlink()
            and pointer.is_file()
            and pointer.read_text() == run
        )
        c = Context.read(runs / run)
        counters = RETIRED[platform]
        if platform == "oci":
            public = "address" in c.config
            require(not public or c.config["address"] == "ephemeral-ipv4")
            require(
                plan["agent"]["address"]
                == ("ephemeral-ipv4" if public else "private-nat")
            )
            counters += ("gateway" if public else "nat",)
        require(
            canonical(c.plan) == canonical(plan)
            and c.config.get("mode") == "guest-agent"
            and c.config.get("output") == "json"
            and c.phase == "closed"
            and c.cleanup_failure is None
            and c.state.get("pending") is None
            and not c.state.get("address_unconfirmed")
            and canonical(c.state.get("remaining"))
            == canonical(dict.fromkeys(counters, 0))
            and "output_sha256" not in c.state
            and "wire_sha256" not in c.state
        )
        for path in (
            c.directory / "output.json",
            self.file("receipt", n),
            self.file("report", n),
        ):
            require(not path.is_symlink() and not path.exists())
        if "guest_step" in c.state or "guest_code" in c.state:
            require(c.state.get("guest_step") in ("download", "inference"))
            if "guest_code" in c.state:
                code = c.state["guest_code"]
                require(
                    type(code) is int
                    and (
                        41 <= code <= 48
                        or (
                            platform == "oci"
                            and c.state.get("guest_step") == "download"
                            and 51 <= code <= 59
                        )
                    )
                )
        src = self.file("mission", n)
        raw = canonical(load(src))
        require(
            not c.test.is_symlink()
            and c.test.read_bytes() == src.read_bytes() == raw
            and plan["test_sha256"] == digest(raw)
        )
        if c.result == "unknown":
            # OCI records launch intent before the request. Even launch=False
            # means an attempt was made and cannot qualify as a setup failure.
            require(
                platform == "oci"
                and c.failure == "ServiceError"
                and c.state.get("creating") is True
                and c.state.keys().isdisjoint(
                    {
                        "launch",
                        "vm",
                        "boot",
                        "capture",
                        "captures",
                        "guest",
                        "guest_step",
                        "guest_code",
                        "result_sha256",
                    }
                )
            )
        else:
            require(
                c.result == "failed"
                and c.failure == "ValueError"
                and c.state.get("guest") == "FAIL"
                and c.state.get("result_sha256")
                == digest((provider_island.marker(c) + " FAIL").encode())
            )
        mission = provider_guest.mission(raw)
        require(mission["stage"] == STAGES[n])
        if n:
            prior = json.loads(load(self.file("report", n - 1))["body"])
            require(canonical(prior["output"]) == canonical(mission["prior"]))
        fresh = workflow.prepare_assignment(
            **inputs, input_revision="sha256:" + digest(raw)
        )
        require(
            canonical(load(self.file("assignment", n))) == canonical(fresh)
            and plan["assignment_sha256"] == digest(canonical(fresh))
        )
        # verify_receipt is deliberately success-only. Require the exact negative
        # receipt independently recomputed from this closed journal instead.
        receipt = load_object(c.directory / "receipt.json", 65536)
        require(canonical(receipt) == canonical(c.receipt()))
        return receipt

    async def fail(self, n, run, approved):
        # A diagnostic upgrade can change today's launcher hash. Retain the
        # signed predecessors and original plan, never authorize a new launch.
        self._sealed(n)
        inputs = self.inputs(n, failing=True)
        task = inputs["task"]
        tid = task["id"]
        require(not verify_run_artifacts(self.sdd, tid, hmac_key=self.seal()))
        receipt = self._failed_receipt(n, run, approved, inputs)
        pin = receipt["receipt_sha256"]
        setup = receipt["result"] == "unknown"
        terminal = "oci_setup_failed" if setup else "guest_failed"
        event = (
            f"OCI setup failed before VM launch for {run}"
            if setup
            else f"Guest run {run} failed"
        )
        reason = f"{event}. Cleanup confirmed. Receipt sha256:{pin}."
        await self.st.fail(tid, reason, terminal_reason=terminal)
        await self.st.flush_buffer()
        replay = Drill(self.home, self.ref, self.pin).task(n)
        require(
            replay.id == tid
            and replay.status == TaskStatus.FAILED
            and replay.version == task["version"] + 1
            and replay.result_summary == reason
            and replay.terminal_reason == terminal
        )
        return dict(
            task_id=tid, run=run, status="failed", receipt_sha256=pin, approved=False
        )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--reference", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("init")
    for mode in ("plan", "record", "finish", "verify", "fail"):
        cmd = sub.add_parser(mode)
        cmd.add_argument("stage", choices=CLOUDS)
        if mode == "plan":
            cmd.add_argument("--config", required=True, type=Path)
        if mode in ("record", "fail"):
            cmd.add_argument("--run", required=True)
            cmd.add_argument("--approved-plan", required=True)
        if mode == "finish":
            cmd.add_argument("--reviewed-report", required=True)
    args = parser.parse_args()
    home = args.home.absolute()
    if args.action == "init":
        home.mkdir(mode=0o700)
    require(
        home.is_dir()
        and not home.is_symlink()
        and not home.stat().st_mode & 0o077
        and home.stat().st_uid == os.getuid()
    )
    with locking.exclusive(home, digest(b"guest-drill")[:32]):
        board = Drill(home, args.reference, args.sha256)
        if args.action == "init":
            return await board.init()
        n = CLOUDS.index(args.stage)
        if args.action == "plan":
            return await board.plan(n, load(args.config))
        if args.action == "record":
            return board.record(n, args.run, args.approved_plan)
        if args.action == "fail":
            return await board.fail(n, args.run, args.approved_plan)
        if args.action == "finish":
            return await board.finish(n, args.reviewed_report)
        return board.checked(n + 1)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        print(json.dumps(asyncio.run(main()), indent=2))
    except (
        ValueError,
        OSError,
        TypeError,
        AttributeError,
        KeyError,
        IndexError,
        StopIteration,
        RuntimeError,
    ):
        print(
            "Drill state unconfirmed. Retain the original board and inspect the task and run before proceeding.",
            file=sys.stderr,
        )
        sys.exit(2)
