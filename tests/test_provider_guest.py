"""Offline guest-agent plans, startup payloads, serial evidence and replay."""

import base64
import copy
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
import zipfile
import zlib

import pytest

from roplu.provisioning import guest_agent as agent
from roplu.provisioning import guest as guest
from roplu.provisioning.drivers import island as island
from roplu.provisioning import output as provider_output, workflow as provider_workflow
from roplu import providers
from roplu.integrations import workflow
from roplu.provisioning.core import Context, digest
from roplu.evidence.records import canonical
from test_provider_output import RUN, SETTINGS, frames

FLOW = "disaster-recovery-drill"
STAGES = agent.STAGES
PLATFORMS = ("aws-ec2", "gcp-compute", "oci")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*a, **kw):
        pytest.fail("no live provider or model calls")

    monkeypatch.setattr(Context, "command", forbidden)
    monkeypatch.setattr(agent, "infer", forbidden)
    monkeypatch.setattr(agent, "download", forbidden)
    monkeypatch.setattr(island, "provision", forbidden)
    monkeypatch.setattr(island, "execute", forbidden)


def checksum(value):
    return digest(canonical(value))


def turn(token, tool):
    return dict(token=token, tool=tool, ms=42, prompt=digest(tool.encode()))


@pytest.fixture
def chain(tmp_path):
    # Build only our own synthetic input. No report bytes are opened as SQLite.
    source = tmp_path / "fixture.db"
    with sqlite3.connect(source) as db:
        db.execute("PRAGMA page_size=4096")
        db.execute("CREATE TABLE checks(id INTEGER PRIMARY KEY,result TEXT)")
        db.executemany("INSERT INTO checks VALUES(?,?)", agent.inventory())
    db.close()
    raw = source.read_bytes()
    tasks = []
    outputs = []
    for i, stage in enumerate(STAGES):
        task = dict(stage=stage, challenge=str(i + 1) * 16)
        out = dict(
            **task,
            model=agent.MODEL,
            engine=agent.ENGINE,
            arch="x86_64",
            boot=digest(stage.encode())[:24],
            inference="guest-cpu",
            model_sha256=agent.ASSETS["model.gguf"][1],
            count=22,
            digest=digest(agent.pack(agent.inventory())),
        )
        if i:
            task["prior"] = outputs[-1]
            out["input_sha256"] = checksum(task["prior"])
        if i == 0:
            out.update(
                snapshot=base64.b64encode(zlib.compress(raw, 9)).decode(),
                image_sha256=digest(raw),
                trace=[turn("A", "online_backup"), turn("B", "integrity_check")],
            )
        elif i == 1:
            out.update(
                rows=agent.inventory(),
                candidates=["CORRUPT", "VALID"],
                trace=[
                    turn("A", "restore_A"),
                    turn("A", "recover_backup"),
                    turn("A", "integrity_check"),
                ],
            )
        else:
            out.update(
                unknown=2,
                audited=2,
                parity=True,
                trace=[turn("B", "compare_rows"), turn("B", "audit_unknown")],
            )
        tasks.append(task)
        outputs.append(out)
    return tasks, outputs


def setup(tmp_path, task, platform="aws-ec2"):
    root = tmp_path / RUN
    root.mkdir(exist_ok=True)
    test = root / "mission.json"
    test.write_bytes(canonical(task))
    config = dict(**SETTINGS[platform], mode="guest-agent", output="json")
    assignment = dict(
        schema="roplu.assignment.v1",
        mode="reference-only",
        workflow=FLOW,
        task_id="T1",
        stage=task["stage"],
        input_revision="sha256:" + checksum(task),
    )
    return test, config, assignment


def prepared(tmp_path, task, platform="aws-ec2"):
    test, config, assignment = setup(tmp_path, task, platform)
    plan, data = providers.prepare(platform, config, test, 550, "T1", assignment)
    assert data == test.read_bytes() and plan["assignment_sha256"] == checksum(
        assignment
    )
    return Context(
        platform, RUN, config, test.parent, test, 550, plan=plan, phase="executing"
    )


@pytest.mark.parametrize("idx", range(3))
@pytest.mark.parametrize("platform", PLATFORMS)
def test_reviewed_plan_and_guest_payload(tmp_path, chain, platform, idx):
    tasks, outputs = chain
    ctx = prepared(tmp_path, tasks[idx], platform)
    plan = ctx.plan
    assert plan["execution"] == {"scope": "provider", "profile": "guest-agent"}
    assert plan["kind"] == "mission" and plan["output"] == "provider-visible-json"
    assert plan["test_sha256"] == checksum(tasks[idx])
    profile = plan["agent"]
    assert profile["machine"] == plan["vm"]["machine"]
    assert (
        profile["machine"]
        == {
            "aws-ec2": "t3.small",
            "gcp-compute": "e2-small",
            "oci": "VM.Standard.E2.1.Micro",
        }[platform]
    )
    assert profile["bootstrap"] == "outbound-https"
    assert profile["address"] == (
        "private-nat" if platform == "oci" else "ephemeral-ipv4"
    )
    assert profile["assets"] == {key: row[1] for key, row in agent.ASSETS.items()}
    assert profile["agent_sha256"] == digest(guest.source())
    assert profile["inbound"] == "deny" and profile["inference"] == "offline-cpu"
    startup = island.script(ctx)
    assert len(startup) <= 16384 and startup.startswith(b"#cloud-boothook") == (
        platform == "oci"
    )
    script = startup.decode()
    program, task = re.findall(r"printf '%s' '([A-Za-z0-9+/=]+)'", script)
    assert zlib.decompress(base64.b64decode(program, validate=True)) == guest.source()
    assert base64.b64decode(task, validate=True) == ctx.test.read_bytes()
    assert digest(guest.source()) in script and plan["test_sha256"] in script
    assert (
        script.index('"$worker" fetch')
        < script.index("unshare --net")
        < script.index('"$worker" run')
    )
    assert provider_output.emit(island.marker(ctx)) in script
    guest.verify(ctx, outputs[idx])


@pytest.mark.parametrize(
    "change",
    [
        None,
        {"stage": STAGES[2]},
        {"workflow": "another"},
        {"mode": "auto"},
        {"input_revision": "sha256:" + "0" * 64},
        {"task_id": "T2"},
    ],
)
def test_prepare_requires_matching_workflow_assignment(tmp_path, chain, change):
    path, config, assignment = setup(tmp_path, chain[0][0])
    with pytest.raises(ValueError):
        providers.prepare(
            "aws-ec2",
            config,
            path,
            550,
            "T1",
            None if change is None else assignment | change,
        )


@pytest.mark.parametrize(
    "platform,changes,timeout",
    [
        ("aws-ec2", {}, 509),
        ("aws-ec2", {}, 601),
        ("aws-ec2", {"output": "text"}, 550),
        ("aws-ec2", {"runtime": "local"}, 550),
        ("azure-vm", {}, 550),
        ("local", {}, 550),
    ],
)
def test_prepare_rejects_mixed_or_unbounded_profile(
    tmp_path, chain, platform, changes, timeout
):
    path, config, assignment = setup(tmp_path, chain[0][0])
    with pytest.raises(ValueError):
        providers.prepare(platform, config | changes, path, timeout, "T1", assignment)


def test_launch_rechecks_profile_before_creating_home(tmp_path, chain):
    ctx = prepared(tmp_path, chain[0][0])
    home = tmp_path / "private"
    for changes in (
        {"agent": guest.profile("gcp-compute")},
        {"kind": "python"},
        {"execution": {"scope": "provider", "profile": "isolated-python"}},
        {"assignment_sha256": None},
        {"output": None},
    ):
        plan = ctx.plan | changes
        with pytest.raises(ValueError):
            providers.launch(
                home, plan, ctx.config, ctx.test.read_bytes(), checksum(plan)
            )
        assert not home.exists()


def test_changed_guest_source_and_profile(tmp_path, chain, monkeypatch):
    ctx = prepared(tmp_path, chain[0][0])
    original = guest.source()
    monkeypatch.setattr(guest, "source", lambda: original + b"\n")
    with pytest.raises(ValueError):
        island.script(ctx)
    with pytest.raises(ValueError):
        guest.verify(ctx, chain[1][0])


def test_mission_is_canonical_and_uses_the_immediate_predecessor(chain):
    tasks, outputs = chain
    for data in (
        canonical(tasks[0]) + b"\n",
        canonical(tasks[0] | {"prior": outputs[0]}),
        canonical(tasks[1] | {"prior": outputs[1]}),
        canonical(tasks[2] | {"prior": outputs[0]}),
        canonical(tasks[0] | {"stage": STAGES[1]}),
        canonical(tasks[0] | {"challenge": "no"}),
        canonical(tasks[0] | {"instruction": "unexpected"}),
        b'["test"]',
    ):
        with pytest.raises(ValueError):
            guest.mission(data)


@pytest.mark.parametrize("size", [4096, 8192, 8193])
def test_snapshot_size_and_format_even_with_matching_hash(chain, size):
    header = b"SQLite format 3\0" if size != 8192 else b""
    raw = header.ljust(size, b"x")
    forged = chain[1][0] | dict(
        snapshot=base64.b64encode(zlib.compress(raw)).decode(), image_sha256=digest(raw)
    )
    with pytest.raises(ValueError):
        guest.check_output(forged, STAGES[0])


def test_snapshot_trailing_bytes_and_wrong_digest(chain):
    initial = chain[1][0]
    extra = base64.b64encode(base64.b64decode(initial["snapshot"]) + b"x").decode()
    for change in ({"snapshot": extra}, {"image_sha256": "0" * 64}):
        with pytest.raises(ValueError):
            guest.mission(canonical(chain[0][1] | {"prior": initial | change}))


@pytest.mark.parametrize(
    "field,value",
    [
        ("boot", int("1" * 24)),
        ("challenge", int("1" * 16)),
        ("model", "wrong"),
        ("engine", "wrong"),
        ("model_sha256", "1" * 64),
        ("input_sha256", int("1" * 64)),
        ("digest", "0" * 64),
        ("arch", "arm64"),
        ("inference", "local"),
        ("count", 22.0),
        ("unexpected", True),
    ],
)
def test_reject_invalid_guest_evidence(chain, field, value):
    with pytest.raises(ValueError):
        guest.check_output(chain[1][1] | {field: value}, STAGES[1])


def test_restoration_and_audit_choices(chain):
    output = chain[1][1]
    for change in (
        {"tool": "restore_B"},
        {"token": "C"},
        {"ms": True},
        {"ms": 150001},
        {"prompt": int("1" * 64)},
    ):
        altered = copy.deepcopy(output)
        altered["trace"][0].update(change)
        with pytest.raises(ValueError):
            guest.check_output(altered, STAGES[1])
    for change in (
        {"candidates": ["VALID", "CORRUPT"]},
        {"rows": output["rows"][::-1]},
        {"trace": [output["trace"][1], *output["trace"][1:]]},
        {"trace": [output["trace"][0], output["trace"][2]]},
    ):
        with pytest.raises(ValueError):
            guest.check_output(output | change, STAGES[1])
    for change in (
        {"parity": 1},
        {"audited": 22},
        {"audited": 2.0},
        {"unknown": 2.0},
        {"unknown": 0},
    ):
        with pytest.raises(ValueError):
            guest.check_output(chain[1][2] | change, STAGES[2])


def test_result_is_bound_to_reviewed_mission_not_only_its_challenge(tmp_path, chain):
    tasks, outputs = chain
    ctx = prepared(tmp_path, tasks[1])
    result = outputs[1]
    for change in ({"input_sha256": "1" * 64}, {"challenge": "4" * 16}):
        with pytest.raises(ValueError):
            guest.verify(ctx, result | change)
    altered = copy.deepcopy(tasks[1])
    altered["prior"]["trace"][0]["ms"] += 1
    ctx.test.write_bytes(canonical(altered))
    with pytest.raises(ValueError):
        guest.verify(ctx, result | {"input_sha256": checksum(altered["prior"])})


def graph(root):
    rows = []
    for i, stage in enumerate(STAGES):
        rows.append(
            dict(
                id=stage,
                depends_on=list(STAGES[max(0, i - 1) : i]),
                role="tester",
                timeout_seconds=550,
                approval_gates=["review"],
            )
        )
    stages = []
    for row in rows:
        item = row | dict(role_known=True)
        stages.append(item | dict(stage_sha256=checksum(item)))
    plan = dict(
        schema="bernstein.org-kit.workflow-plan.v1",
        workflow=FLOW,
        stages=stages,
        execution_order=list(STAGES),
        completion_nodes=[STAGES[-1]],
    )
    plan["plan_hash"] = checksum(plan)
    ref = root / "graph.json"
    ref.write_bytes(
        canonical(
            dict(
                kind="graph",
                id=FLOW,
                mode="reference-only",
                version=1,
                plan_hash=plan["plan_hash"],
                completion_nodes=plan["completion_nodes"],
                stages=rows,
            )
        )
    )
    return dict(
        reference=ref,
        expected_sha256=digest(ref.read_bytes()),
        plan=plan,
        version="4.0.0",
    )


def serial(ctx, value):
    marker = island.marker(ctx)
    return "\n".join(
        [
            f"{marker} STEP inference",
            *frames(marker, canonical(value)),
            f"{marker} PASS",
        ]
    )


def test_three_stage_handoff_and_replay_require_retained_output(
    tmp_path, chain, monkeypatch
):
    tasks, outputs = chain
    inputs = graph(tmp_path)
    dispatched = []
    prior = None

    def execute(ctx):
        i = PLATFORMS.index(ctx.platform)
        dispatched.append(ctx.platform)
        assert island.observe(ctx, serial(ctx, outputs[i]))

    monkeypatch.setattr(island, "provision", lambda c: None)
    monkeypatch.setattr(island, "execute", execute)
    monkeypatch.setattr(island, "remove", lambda c: c.save(remaining={"vm": 0}))
    for i, platform in enumerate(PLATFORMS):
        key = f"T{i}"
        options = dict(
            **inputs,
            stage_id=STAGES[i],
            accepted=set(STAGES[:i]),
            task=dict(id=key, role="tester", status="in_progress"),
        )
        task = tasks[i].copy()
        if i:
            task["prior"] = prior
        path, config, _ = setup(tmp_path, task, platform)
        assignment = workflow.prepare_assignment(
            **options, input_revision="sha256:" + checksum(task)
        )
        plan, data = providers.prepare(platform, config, path, 550, key, assignment)
        args = (tmp_path / "runs", plan, config, data, checksum(plan))
        run = providers.launch(*args)
        assert run.phase == "closed" and run.result == "passed"
        assert (
            run.test.name == "mission.json" and run.state["guest_step"] == "inference"
        )
        assert providers.launch(*args).receipt() == run.receipt()
        assert providers.cleanup(tmp_path / "runs", run.name).receipt() == run.receipt()
        report_args = dict(
            **options,
            assignment=assignment,
            expected_run=run.name,
            reviewed_plan_sha256=checksum(plan),
        )
        envelope = provider_workflow.report(run.directory, **report_args)
        report = json.loads(envelope["content"]["body"])
        assert report["agent"] == plan["agent"] and report["output"] == outputs[i]
        assert report["receipt"]["output_sha256"] == checksum(report["output"])
        assert report["approved"] is False and envelope["approved"] is False
        assert options["task"]["status"] == "in_progress"
        prior = report["output"]
        retained = run.directory / "output.json"
        original = retained.read_bytes()
        retained.write_bytes(canonical(prior | {"challenge": "f" * 16}))
        with pytest.raises(ValueError):
            provider_workflow.report(run.directory, **report_args)
        with pytest.raises(ValueError):
            providers.launch(*args)
        retained.write_bytes(original)
    assert dispatched == list(PLATFORMS)


@pytest.mark.parametrize("idx", range(3))
def test_valid_serial_hash_does_not_mask_wrong_challenge(tmp_path, chain, idx):
    ctx = prepared(tmp_path, chain[0][idx])
    message = serial(ctx, chain[1][idx] | {"challenge": "e" * 16})
    with pytest.raises(ValueError):
        island.observe(ctx, message)
    assert "guest" not in ctx.state and "result_sha256" not in ctx.state


@pytest.mark.parametrize("snapshot", [None, "?", "YQ=="])
def test_invalid_snapshot_encoding_or_compression(chain, snapshot):
    with pytest.raises(ValueError):
        guest.check_output(chain[1][0] | dict(snapshot=snapshot), STAGES[0])


def test_non_agent_mode_does_not_download_or_request_bootstrap(tmp_path):
    job = tmp_path / "job.py"
    job.write_bytes(b"print(1)\n")
    config = dict(mode="isolated-python", **SETTINGS["aws-ec2"])
    plan, _ = providers.prepare("aws-ec2", config, job, 180, "T1")
    assert plan["kind"] == "python" and "agent" not in plan
    assert plan["execution"] == dict(scope="provider", profile="isolated-python")
    ctx = Context("aws-ec2", RUN, config, tmp_path, job, 180, plan=plan)
    assert b"agent.py" not in island.script(ctx)


def test_missing_output_and_changed_model_pin_rejected(tmp_path, chain):
    path, config, assignment = setup(tmp_path, chain[0][0])
    del config["output"]
    with pytest.raises(ValueError):
        providers.prepare("aws-ec2", config, path, 550, "T1", assignment)
    ctx = prepared(tmp_path, chain[0][0])
    ctx.plan["agent"]["assets"]["model.gguf"] = "f" * 64
    with pytest.raises(ValueError):
        guest.verify(ctx, chain[1][0])
    with pytest.raises(ValueError):
        providers.launch(
            tmp_path / "home",
            ctx.plan,
            ctx.config,
            ctx.test.read_bytes(),
            checksum(ctx.plan),
        )


def test_odd_challenge_reverses_the_restore_choice(chain):
    output = chain[1][1]
    candidate = output | dict(
        challenge="f" * 16,
        candidates=["VALID", "CORRUPT"],
        trace=[turn("A", "restore_A"), turn("B", "quick_check")],
    )
    guest.check_output(candidate, STAGES[1])
    with pytest.raises(ValueError):
        guest.check_output(candidate | {"challenge": "2" * 16}, STAGES[1])


@pytest.mark.parametrize(
    "challenge,valid,damaged,candidates",
    [("0", "B", "A", ["CORRUPT", "VALID"]), ("f", "A", "B", ["VALID", "CORRUPT"])],
)
@pytest.mark.parametrize(
    "token,method", [("A", "recover_backup"), ("B", "recover_copy")]
)
def test_only_rejected_selection_permits_a_recovery_method(
    chain, challenge, valid, damaged, candidates, token, method
):
    output = chain[1][1] | dict(challenge=challenge * 16, candidates=candidates)
    good = turn(valid, "restore_" + valid)
    bad = turn(damaged, "restore_" + damaged)
    fallback = turn(token, method)
    check = turn("A", "integrity_check")
    for trace in ([good, check], [bad, fallback, check]):
        report = output | dict(trace=trace)
        guest.check_output(report, STAGES[1])
        mission = chain[0][2] | dict(prior=report)
        assert guest.mission(canonical(mission)) == mission
    for trace in (
        [bad, check],
        [good, fallback, check],
        [fallback, check],
        [bad, fallback, fallback, check],
        [bad, turn("B" if token == "A" else "A", method), check],
        *(
            [first, turn(second, "restore_" + second), check]
            for first in (good, bad)
            for second in ("A", "B")
        ),
    ):
        report = output | dict(trace=trace)
        with pytest.raises(ValueError):
            guest.check_output(report, STAGES[1])
        with pytest.raises(ValueError):
            guest.mission(canonical(chain[0][2] | dict(prior=report)))


def test_guest_source_matches_zip_import(tmp_path):
    archive = tmp_path / "roplu.zip"
    with zipfile.ZipFile(archive, "w") as package:
        root = Path(agent.__file__).parents[1]
        for path in (*root.rglob("*.py"), *root.rglob("*.toml")):
            package.write(path, "roplu/" + path.relative_to(root).as_posix())
    # Offline handoff verification can run directly from the reviewed wheel.
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from roplu.provisioning.guest import profile; "
        "print(profile('aws-ec2')['agent_sha256'])"
    )
    observed = subprocess.check_output(
        [sys.executable, "-I", "-B", "-c", code, str(archive)],
        text=True,
        cwd=tmp_path,
    )
    assert observed.strip() == digest(Path(agent.__file__).read_bytes())


def test_oci_ephemeral_egress_requires_a_new_approval(tmp_path, chain):
    task = chain[0][2]
    test, config, assignment = setup(tmp_path, task, "oci")
    private, _ = providers.prepare("oci", config, test, 550, "T1", assignment)
    public = dict(config, address="ephemeral-ipv4")
    plan, data = providers.prepare("oci", public, test, 550, "T1", assignment)
    assert plan["agent"]["address"] == "ephemeral-ipv4"
    assert plan["agent"]["inbound"] == "deny"
    assert private["test_sha256"] == plan["test_sha256"]
    assert private["config_sha256"] != plan["config_sha256"]
    for cfg, approved in ((public, private), (config, plan)):
        with pytest.raises(ValueError, match="exact plan"):
            providers.launch(tmp_path / "new", plan, cfg, data, checksum(approved))
    assert not (tmp_path / "new").exists()
    for address in ("", "auto", None, "reserved", True):
        with pytest.raises(ValueError):
            providers.prepare(
                "oci", dict(config, address=address), test, 550, "T1", assignment
            )


def test_oci_public_startup_waits_for_network_and_binds_helper(
    tmp_path, chain, monkeypatch
):
    task = chain[0][2]
    test, config, assignment = setup(tmp_path, task, "oci")
    config["address"] = "ephemeral-ipv4"
    plan, _ = providers.prepare("oci", config, test, 550, "T1", assignment)
    ctx = Context("oci", RUN, config, test.parent, test, 550, plan=plan)
    startup = island.script(ctx)
    assert startup.startswith(b"#!/bin/sh") and len(startup) <= 16384
    assert b'"$helper" "$worker"' in startup and b"unshare --net" in startup
    subprocess.run(["/bin/sh", "-n"], input=startup, check=True, timeout=5)
    data = guest.oci_fetch_source()
    assert base64.b64encode(data) in startup
    assert digest(data) == plan["agent"]["fetch_sha256"]
    monkeypatch.setattr(guest, "oci_fetch_source", lambda: data + b"changed")
    with pytest.raises(ValueError, match="bootstrap changed"):
        island.script(ctx)
