"""Replay Compute Engine responses for a synthetic trial. No cloud subprocess."""

import json

import pytest

from roplu.provisioning.drivers import gce as gce
from roplu.provisioning import profiles
from roplu.provisioning.core import Context, digest
from roplu.evidence.records import canonical

NAME = "roplu-0123456789abcdef"
IP = "203.0.113.7"


class Project:
    def __init__(self):
        self.objects = {}
        self.created = {}
        self.deleted = []
        self.address_reads = 0
        self.reserved = False
        self.fault = None
        self.refused = None
        self.hidden = {}

    def command(self, argv, *, timeout):
        assert argv[:2] == ["gcloud", "compute"]
        assert argv[-3:] == ["--project=fixture-project", "--quiet", "--format=json"]
        assert timeout == 150
        args = argv[2:-3]
        if args == ["project-info", "describe"]:
            return json.dumps({"name": "fixture-project"})
        if args[0] == "addresses":
            assert args == ["addresses", "list", "--filter=address=" + IP]
            self.address_reads += 1
            return json.dumps([{"address": IP}] if self.reserved else [])
        if args[:2] == ["networks", "subnets"]:
            args = ["subnets", *args[2:]]
        kind, op, target, *flags = args
        key = (kind, target.removeprefix("--filter=name="))
        if op == "list":
            if self.hidden.get(kind):
                self.hidden[kind] -= 1
                return "[]"
            return json.dumps([self.objects[key]] if key in self.objects else [])
        if op == "delete":
            users = dict(
                subnets=("instances",), networks=("subnets", "firewall-rules")
            ).get(kind, ())
            if any(user in users for user, _ in self.objects):
                raise ValueError("resource in use")
            self.deleted.append(key)
            del self.objects[key]
            if kind == "instances":
                del self.objects["disks", NAME]
            return ""
        assert op == "create" and key not in self.objects
        if key == self.refused:
            raise ValueError("create refused")
        self.created[key] = flags
        item = dict(name=target, id=str(len(self.created)), description=NAME)
        self.objects[key] = item
        if kind == "firewall-rules":
            inbound = target == NAME + "-in"
            allow = target == NAME + "-https"
            item.update(
                network="global/networks/" + NAME,
                direction="INGRESS" if inbound else "EGRESS",
                priority=int(
                    next(s.split("=")[1] for s in flags if s.startswith("--priority="))
                ),
            )
            item["sourceRanges" if inbound else "destinationRanges"] = ["0.0.0.0/0"]
            if allow:
                item["allowed"] = [dict(IPProtocol="tcp", ports=["443"])]
                if self.fault == "wide-rule":
                    item["allowed"][0]["ports"].append("80")
                elif self.fault == "lost-rule":
                    raise ValueError("lost create reply")
            else:
                item["denied"] = [dict(IPProtocol="all")]
        if kind == "instances":
            guest = "--no-address" not in flags
            nic = dict(
                network="global/networks/" + NAME,
                subnetwork="regions/us-west1/subnetworks/" + NAME,
            )
            if guest and self.fault != "missing-ip":
                nic["accessConfigs"] = [dict(type="ONE_TO_ONE_NAT", natIP=IP)]
            item.update(
                labels={"roplu": NAME},
                selfLink="instances/" + NAME,
                networkInterfaces=[nic],
                machineType="zones/us-west1-a/machineTypes/"
                + ("e2-small" if guest else "e2-micro"),
                disks=[dict(autoDelete=True, source="disks/" + NAME)],
                scheduling=dict(
                    instanceTerminationAction="DELETE",
                    maxRunDuration={"seconds": "600" if guest else "300"},
                ),
            )
            self.objects["disks", NAME] = dict(
                name=NAME, id="77", users=[item["selfLink"]]
            )
            if self.fault == "lost-vm":
                raise ValueError("lost create reply")
            if self.fault == "iam":
                item["serviceAccounts"] = [{"email": "not-used@example.invalid"}]
            if self.fault == "duration":
                item["scheduling"]["maxRunDuration"]["seconds"] = "601"
        return json.dumps([item])


@pytest.fixture
def trial(tmp_path, monkeypatch):
    directory = tmp_path / NAME
    directory.mkdir()
    config = dict(
        mode="guest-agent",
        project="fixture-project",
        zone="us-west1-a",
        image="debian-13-trixie-v20261201",
    )
    plan = dict(
        kind="python",
        platform="gcp-compute",
        timeout=400,
        config_sha256=digest(canonical(config)),
    )
    plan.update(profiles.resolve("gcp-compute", config))
    ctx = Context(
        "gcp-compute", NAME, config, directory, directory / "job.py", 400, plan=plan
    )
    project = Project()
    monkeypatch.setattr(
        Context,
        "command",
        lambda self, argv, *, timeout: project.command(argv, timeout=timeout),
    )
    monkeypatch.setattr(gce.time, "sleep", lambda _: None)
    return ctx, project


@pytest.mark.parametrize("mode", ["isolated-python", "guest-agent"])
def test_network_and_teardown(trial, mode):
    ctx, p = trial
    ctx.config.update(mode=mode, vm=dict(subnet_cidr="172.24.10.16/28"))
    ctx.plan["config_sha256"] = digest(canonical(ctx.config))
    ctx.plan.update(profiles.resolve(ctx.platform, ctx.config))
    gce.provision(ctx)
    vm = p.created["instances", NAME]
    assert "--range=172.24.10.16/28" in p.created["subnets", NAME]
    assert {
        "--image-project=debian-cloud",
        "--boot-disk-type=pd-standard",
        "--boot-disk-size=10GB",
    } <= set(vm)
    inbound = p.created["firewall-rules", NAME + "-in"]
    outbound = p.created["firewall-rules", NAME + "-out"]
    assert {
        "--no-service-account",
        "--no-scopes",
        "--instance-termination-action=DELETE",
        "--boot-disk-auto-delete",
    } <= set(vm)
    assert {
        "--direction=INGRESS",
        "--action=DENY",
        "--rules=all",
        "--priority=0",
        "--source-ranges=0.0.0.0/0",
    } <= set(inbound)
    assert {
        "--direction=EGRESS",
        "--action=DENY",
        "--rules=all",
        "--destination-ranges=0.0.0.0/0",
    } <= set(outbound)
    keys = {"net", "sub", "in", "out", "vm", "disk"}
    if mode == "guest-agent":
        assert {"--machine-type=e2-small", "--max-run-duration=600s"} <= set(vm)
        assert not any("address" in s for s in vm)
        assert "--priority=1" in outbound
        allow = p.created["firewall-rules", NAME + "-https"]
        assert {
            "--direction=EGRESS",
            "--action=ALLOW",
            "--rules=tcp:443",
            "--priority=0",
            "--destination-ranges=0.0.0.0/0",
        } <= set(allow)
        assert ctx.state["ephemeral_ipv4"] == IP
        keys.update(["https", "ephemeral_ipv4"])
    else:
        assert {
            "--machine-type=e2-micro",
            "--max-run-duration=300s",
            "--no-address",
        } <= set(vm)
        assert "--priority=0" in outbound
        assert ("firewall-rules", NAME + "-https") not in p.created
    gce.remove(ctx)
    assert p.address_reads == (2 if mode == "guest-agent" else 0)
    assert not p.objects and ctx.state["remaining"] == dict.fromkeys(keys, 0)
    assert p.deleted[0] == ("instances", NAME)
    gce.remove(ctx)
    assert len(p.deleted) == len(p.created)


@pytest.mark.parametrize(
    "fault", ["wide-rule", "lost-rule", "lost-vm", "iam", "duration"]
)
def test_reconcile_partial_provision_from_journal(trial, fault):
    ctx, p = trial
    p.fault = fault
    with pytest.raises(ValueError):
        gce.provision(ctx)
    if fault in ("wide-rule", "lost-rule"):
        assert ("instances", NAME) not in p.created
    restored = Context.read(ctx.directory)
    gce.remove(restored)
    assert not p.objects and not any(restored.state["remaining"].values())
    if fault == "lost-vm":
        assert restored.state["ephemeral_ipv4"] == IP and p.address_reads == 1


def test_promoted_address_is_held_and_never_released(trial):
    ctx, p = trial
    gce.provision(ctx)
    p.reserved = True
    with pytest.raises(ValueError):
        gce.remove(ctx)
    assert "remaining" not in ctx.state and not p.objects
    p.reserved = False
    gce.remove(ctx)
    assert ctx.state["remaining"]["ephemeral_ipv4"] == 0


def test_replaced_https_rule_never_deleted(trial):
    ctx, p = trial
    gce.provision(ctx)
    key = ("firewall-rules", NAME + "-https")
    p.objects[key]["id"] = "other"
    with pytest.raises(ValueError):
        gce.remove(ctx)
    assert key not in p.deleted and "remaining" not in ctx.state


def test_missing_address_preserves_hold_but_removes_the_owned_vm(trial):
    ctx, p = trial
    p.fault = "missing-ip"
    with pytest.raises(ValueError):
        gce.provision(ctx)
    with pytest.raises(ValueError):
        gce.remove(ctx)
    assert not p.objects
    assert ctx.state["address_unconfirmed"] and "remaining" not in ctx.state


def test_address_is_already_reserved_at_creation(trial):
    ctx, p = trial
    p.reserved = True
    with pytest.raises(ValueError):
        gce.provision(ctx)
    with pytest.raises(ValueError):
        gce.remove(ctx)
    assert not p.objects and p.address_reads == 2
    assert "remaining" not in ctx.state


@pytest.mark.parametrize("step", ["sub", "in", "out", "https", "vm"])
def test_refused_create_leaves_no_network(trial, step):
    ctx, p = trial
    kind, name, _ = gce._objects(ctx)[step]
    p.refused = (kind.split()[-1], name)
    with pytest.raises(ValueError, match="create refused"):
        gce.provision(ctx)
    assert ("networks", NAME) in p.objects
    restored = Context.read(ctx.directory)
    gce.remove(restored)
    assert not p.objects and not any(restored.state["remaining"].values())


def test_vm_listed_late_keeps_its_rules_until_it_is_removed(trial):
    ctx, p = trial
    p.fault = "lost-vm"
    with pytest.raises(ValueError, match="lost create reply"):
        gce.provision(ctx)
    p.hidden = dict(instances=6, disks=1)
    with pytest.raises(ValueError, match="incomplete"):
        gce.remove(ctx)
    assert not p.deleted and "remaining" not in ctx.state
    restored = Context.read(ctx.directory)
    gce.remove(restored)
    assert p.deleted[0] == ("instances", NAME)
    assert not p.objects and not any(restored.state["remaining"].values())
