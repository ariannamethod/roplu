"""Stateful, offline EC2 responses for temporary guest HTTPS and retirement."""

import json

import pytest

from roplu.provisioning.drivers import island as driver
from roplu.provisioning import profiles
from roplu.provisioning.core import Context, digest
from roplu.evidence.records import canonical

NAME = "roplu-0123456789abcdef"
TAGS = [{"Key": "RopluTrial", "Value": NAME}]
TLS = dict(
    IpProtocol="tcp", FromPort=443, ToPort=443, IpRanges=[{"CidrIp": "0.0.0.0/0"}]
)


class Ec2:
    def __init__(self):
        self.vpc = []
        self.subnets = []
        self.gateways = []
        self.instances = []
        self.calls = []
        self.fault = None
        self.refused = None
        self.hidden = 0
        self.unlisted = 0
        self.group = dict(
            GroupName="default",
            GroupId="sg-1",
            VpcId="vpc-1",
            IpPermissions=[
                dict(IpProtocol="-1", UserIdGroupPairs=[dict(GroupId="sg-1")])
            ],
            IpPermissionsEgress=[
                dict(IpProtocol="-1", IpRanges=[dict(CidrIp="0.0.0.0/0")])
            ],
        )
        self.table = dict(
            RouteTableId="rtb-1",
            VpcId="vpc-1",
            Associations=[dict(Main=True)],
            Routes=[dict(DestinationCidrBlock="10.234.117.0/24", GatewayId="local")],
        )
        self.nic = None
        self.requests = {}

    def command(self, argv, timeout):
        assert argv[:5] == ["aws", "--region", "us-east-1", "--output", "json"]
        assert timeout == 50
        service, op, *args = argv[5:]
        assert service == ("sts" if op == "get-caller-identity" else "ec2")
        self.calls.append(op)
        self.requests[op] = args
        if op == self.refused:
            raise ValueError("create refused")
        result = self.respond(op, args)
        if self.fault == op:
            self.fault = None
            raise ValueError("lost reply")
        return json.dumps(result)

    def respond(self, op, args):
        def arg(flag):
            return args[args.index("--" + flag) + 1]

        def check_tags(*kinds):
            tags = [
                json.loads(s) for s in args[args.index("--tag-specifications") + 1 :]
            ]
            assert {tag["ResourceType"]: tag["Tags"] for tag in tags} == dict.fromkeys(
                kinds, TAGS
            )

        if op == "get-caller-identity":
            return dict(Account="123456789012")
        if op == "describe-images":
            return dict(
                Images=[
                    dict(
                        OwnerId="136693071363",
                        Name="debian-13-amd64-test",
                        State="available",
                        RootDeviceName="/dev/xvda",
                    )
                ]
            )
        if op == "create-vpc":
            check_tags("vpc")
            assert not self.vpc
            self.vpc = [dict(VpcId="vpc-1", Tags=TAGS)]
            return dict(Vpc=self.vpc[0])
        if op == "create-subnet":
            check_tags("subnet")
            assert arg("vpc-id") == self.vpc[0]["VpcId"]
            self.subnets = [dict(SubnetId="subnet-1", VpcId="vpc-1", Tags=TAGS)]
            return dict(Subnet=self.subnets[0])
        if op == "describe-security-groups":
            assert "Name=vpc-id,Values=vpc-1" in args
            assert "Name=group-name,Values=default" in args
            return dict(SecurityGroups=[self.group])
        if op.startswith("revoke-security-group-"):
            assert arg("group-id") == "sg-1"
            field = "IpPermissionsEgress" if op.endswith("-egress") else "IpPermissions"
            assert json.loads(arg("ip-permissions")) == self.group[field]
            self.group[field] = []
            return {"Return": True}
        if op == "authorize-security-group-egress":
            assert arg("group-id") == "sg-1"
            assert (
                not self.group["IpPermissions"]
                and not self.group["IpPermissionsEgress"]
            )
            rules = json.loads(arg("ip-permissions"))
            assert rules == [TLS]
            self.group["IpPermissionsEgress"] = rules
            if self.fault == "ingress":
                self.group["IpPermissions"] = [{"IpProtocol": "-1"}]
            elif self.fault == "wide":
                rules[0]["FromPort"] = 80
            elif self.fault == "udp":
                rules[0]["IpProtocol"] = "udp"
            elif self.fault == "extra":
                rules.append({"IpProtocol": "-1"})
            elif self.fault == "group":
                self.group["GroupId"] = "sg-other"
            return {"Return": True}
        if op == "describe-route-tables":
            if "--filters" in args:
                assert {
                    "Name=vpc-id,Values=vpc-1",
                    "Name=association.main,Values=true",
                } <= set(args)
            else:
                assert arg("route-table-ids") == "rtb-1"
            return dict(RouteTables=[self.table])
        if op == "create-internet-gateway":
            check_tags("internet-gateway")
            assert not self.gateways
            self.gateways = [dict(InternetGatewayId="igw-1", Attachments=[], Tags=TAGS)]
            return dict(InternetGateway=self.gateways[0])
        if op in ("attach-internet-gateway", "detach-internet-gateway"):
            assert arg("internet-gateway-id") == "igw-1" and arg("vpc-id") == "vpc-1"
            links = self.gateways[0]["Attachments"]
            if op.startswith("attach"):
                links.append(dict(VpcId="vpc-1", State="available"))
            else:
                assert len(self.table["Routes"]) == 1
                self.unused("PublicIpAddress")
                links.clear()
            return {}
        if op in ("create-route", "delete-route"):
            assert arg("route-table-id") == "rtb-1"
            assert arg("destination-cidr-block") == "0.0.0.0/0"
            routes = self.table["Routes"]
            if op == "create-route":
                assert arg("gateway-id") == "igw-1" and self.gateways[0]["Attachments"]
                routes.append(
                    dict(
                        DestinationCidrBlock="0.0.0.0/0",
                        GatewayId="igw-1",
                        State="active",
                    )
                )
            else:
                assert routes.pop()["GatewayId"] == "igw-1"
            return {"Return": True}
        if op == "run-instances":
            check_tags("instance", "volume", "network-interface")
            assert arg("client-token") == NAME and "--iam-instance-profile" not in args
            (self.nic,) = json.loads(arg("network-interfaces"))
            vm = dict(
                InstanceId="i-1",
                ClientToken=NAME,
                SubnetId="subnet-1",
                VpcId="vpc-1",
                Tags=TAGS,
                State={"Name": "running"},
                SecurityGroups=[dict(GroupId="sg-1")],
            )
            if self.nic["AssociatePublicIpAddress"]:
                vm["PublicIpAddress"] = "203.0.113.1"
            self.instances = [vm]
            return dict(Instances=self.instances)
        if op == "terminate-instances":
            assert arg("instance-ids") == "i-1"
            self.instances[0]["State"]["Name"] = "terminated"
            return {}
        if op == "delete-internet-gateway":
            assert (
                arg("internet-gateway-id") == "igw-1"
                and not self.gateways[0]["Attachments"]
            )
            self.gateways.clear()
            return {}
        if op == "delete-subnet":
            assert arg("subnet-id") == "subnet-1"
            self.unused("SubnetId")
            self.subnets.clear()
            return {}
        if op == "delete-vpc":
            assert arg("vpc-id") == "vpc-1" and not self.subnets
            self.vpc.clear()
            return {}
        if "--filters" in args:
            assert arg("filters") == "Name=tag:RopluTrial,Values=" + NAME
        if op == "describe-internet-gateways" and self.hidden:
            self.hidden -= 1
            return dict(InternetGateways=[])
        if op == "describe-instances" and self.unlisted:
            self.unlisted -= 1
            return dict(Reservations=[])
        return {
            "describe-internet-gateways": dict(InternetGateways=self.gateways),
            "describe-vpcs": dict(Vpcs=self.vpc),
            "describe-subnets": dict(Subnets=self.subnets),
            "describe-instances": dict(Reservations=[dict(Instances=self.instances)]),
            "describe-network-interfaces": dict(NetworkInterfaces=[]),
            "describe-volumes": dict(Volumes=[]),
            "describe-addresses": dict(Addresses=[]),
        }[op]

    def unused(self, field):
        if any(
            field in vm and vm["State"]["Name"] != "terminated" for vm in self.instances
        ):
            raise ValueError("resource in use")


@pytest.fixture
def trial(tmp_path, monkeypatch):
    directory = tmp_path / NAME
    directory.mkdir()
    config = dict(
        mode="guest-agent",
        account="123456789012",
        region="us-east-1",
        image="ami-" + "1" * 17,
    )
    plan = dict(
        kind="python",
        platform="aws-ec2",
        timeout=300,
        config_sha256=digest(canonical(config)),
    )
    plan.update(profiles.resolve("aws-ec2", config))
    ctx = Context(
        "aws-ec2", NAME, config, directory, directory / "job.py", 300, plan=plan
    )
    backend = Ec2()
    monkeypatch.setattr(
        Context,
        "command",
        lambda self, argv, *, timeout: backend.command(argv, timeout),
    )
    monkeypatch.setattr(driver.time, "sleep", lambda _: None)
    return ctx, backend


def use_mode(ctx, mode):
    ctx.config["mode"] = mode
    ctx.plan["config_sha256"] = digest(canonical(ctx.config))
    ctx.plan.update(profiles.resolve(ctx.platform, ctx.config))


def test_fresh_guest_https_only_and_retirement_order(trial):
    ctx, ec2 = trial
    driver._aws_up(ctx)
    assert ec2.nic == dict(
        DeviceIndex=0,
        SubnetId="subnet-1",
        AssociatePublicIpAddress=True,
        DeleteOnTermination=True,
        Groups=["sg-1"],
    )
    assert ec2.group["IpPermissions"] == []
    assert ec2.group["IpPermissionsEgress"] == [TLS]
    driver.remove(ctx)
    assert ctx.state["remaining"]["gateway"] == 0 and not any(
        ctx.state["remaining"].values()
    )
    events = [
        op for op in ec2.calls if op.startswith(("delete-", "detach-", "terminate-"))
    ]
    assert events == [
        "terminate-instances",
        "delete-route",
        "detach-internet-gateway",
        "delete-internet-gateway",
        "delete-subnet",
        "delete-vpc",
    ]
    driver.remove(Context.read(ctx.directory))
    assert ec2.calls.count("delete-internet-gateway") == 1


def test_isolated_python_never_adds_internet(trial):
    ctx, ec2 = trial
    use_mode(ctx, "isolated-python")
    driver._aws_up(ctx)
    assert not ec2.nic["AssociatePublicIpAddress"]
    driver.remove(ctx)
    assert "gateway" not in ctx.state["remaining"]
    assert not any(
        "security-group" in op or "gateway" in op or "route" in op for op in ec2.calls
    )


@pytest.mark.parametrize("fault", ["ingress", "wide", "udp", "extra", "group"])
def test_unverified_permissions_prevent_gateway_and_dispatch(trial, fault):
    ctx, ec2 = trial
    ec2.fault = fault
    with pytest.raises(ValueError):
        driver._aws_up(ctx)
    assert (
        "create-internet-gateway" not in ec2.calls and "run-instances" not in ec2.calls
    )
    driver.remove(ctx)
    assert not ec2.vpc and not ec2.subnets


@pytest.mark.parametrize(
    "op",
    [
        "create-internet-gateway",
        "attach-internet-gateway",
        "create-route",
        "run-instances",
    ],
)
def test_lost_creation_reply_retires_only_once_from_disk(trial, op):
    ctx, ec2 = trial
    ec2.fault = op
    with pytest.raises(ValueError, match="lost reply"):
        driver._aws_up(ctx)
    if op == "create-internet-gateway":
        ec2.hidden = 2
    recovered = Context.read(ctx.directory)
    driver.remove(recovered)
    assert recovered.state["gateway"] == "igw-1"
    assert not any(recovered.state["remaining"].values())
    assert ec2.calls.count("delete-internet-gateway") == 1 and not ec2.gateways


@pytest.mark.parametrize(
    "op", ["delete-route", "detach-internet-gateway", "delete-internet-gateway"]
)
def test_cleanup_resumes_on_lost_reply(trial, op):
    ctx, ec2 = trial
    driver._aws_up(ctx)
    ec2.fault = op
    driver.remove(ctx)
    assert ec2.calls.count(op) == 1
    assert not ec2.gateways and not ec2.vpc
    assert ctx.state["remaining"]["gateway"] == 0


@pytest.mark.parametrize("drift", ["gateway", "vpc", "target", "route-vpc", "tag"])
def test_changed_identity_stops_gateway_cleanup(trial, drift):
    ctx, ec2 = trial
    driver._aws_up(ctx)
    gw = ec2.gateways[0]
    if drift == "gateway":
        gw["InternetGatewayId"] = "igw-other"
    elif drift == "vpc":
        gw["Attachments"][0]["VpcId"] = "vpc-other"
    elif drift == "target":
        ec2.table["Routes"][-1]["GatewayId"] = "igw-other"
    elif drift == "route-vpc":
        ec2.table["VpcId"] = "vpc-other"
    else:
        gw["Tags"] = []
    with pytest.raises(ValueError):
        driver._drop_gateway(ctx)
    assert (
        "delete-route" not in ec2.calls and "detach-internet-gateway" not in ec2.calls
    )
    assert "delete-internet-gateway" not in ec2.calls


@pytest.mark.parametrize("change", ["tag", "network", "journal"])
def test_https_requires_tagged_vpc_matching_journal_before_changes(trial, change):
    ctx, ec2 = trial
    ctx.save(creating=True, network="vpc-other" if change == "journal" else "vpc-1")
    ec2.vpc = [
        dict(
            VpcId="vpc-other" if change == "network" else "vpc-1",
            Tags=[] if change == "tag" else TAGS,
        )
    ]
    with pytest.raises(ValueError):
        driver._https(ctx, "vpc-1")
    assert not any("security-group" in op for op in ec2.calls)


def test_existing_tagged_gateway_blocks_creation(trial):
    ctx, ec2 = trial
    ec2.gateways = [dict(InternetGatewayId="igw-existing", Tags=TAGS, Attachments=[])]
    with pytest.raises(ValueError):
        driver._aws_up(ctx)
    driver.remove(ctx)
    assert not any(op.startswith(("create-", "delete-")) for op in ec2.calls)


def test_attached_gateway_and_matching_vpc_do_not_authorize_replacement_table(trial):
    ctx, ec2 = trial
    driver._aws_up(ctx)
    ec2.table["RouteTableId"] = "rtb-other"
    with pytest.raises(ValueError):
        driver._drop_gateway(ctx)
    assert not any(op.startswith(("detach-", "delete-")) for op in ec2.calls)


def test_known_unattached_gateway_cannot_vanish_before_delete_request(trial):
    ctx, ec2 = trial
    driver._aws_up(ctx)
    ec2.gateways[0]["Attachments"] = []
    ec2.table["Routes"].pop()
    ec2.hidden = 60
    with pytest.raises(ValueError, match="cleanup pending"):
        driver.remove(ctx)
    assert "remaining" not in ctx.state
    assert "delete-vpc" not in ec2.calls
    driver.remove(Context.read(ctx.directory))
    assert not ec2.gateways
    assert Context.read(ctx.directory).state["gateway_delete_requested"] == "igw-1"


def test_custom_network_zone_and_reviewed_size_reach_ec2(trial):
    ctx, ec2 = trial
    ctx.config.update(
        mode="isolated-python",
        vm=dict(
            network_cidr="172.19.33.0/24",
            subnet_cidr="172.19.33.64/28",
            availability_zone="us-east-1c",
            machine="t3.small",
        ),
    )
    ctx.plan.update(profiles.resolve(ctx.platform, ctx.config))
    ctx.plan["config_sha256"] = digest(canonical(ctx.config))
    driver._aws_up(ctx)
    assert "172.19.33.0/24" in ec2.requests["create-vpc"]
    assert {"172.19.33.64/28", "us-east-1c"} <= set(ec2.requests["create-subnet"])
    assert "t3.small" in ec2.requests["run-instances"]
    driver.remove(ctx)


@pytest.mark.parametrize("mode", ["isolated-python", "guest-agent"])
@pytest.mark.parametrize("op", ["create-subnet", "run-instances"])
def test_refused_create_leaves_no_network(trial, op, mode):
    ctx, ec2 = trial
    use_mode(ctx, mode)
    ec2.refused = op
    with pytest.raises(ValueError, match="create refused"):
        driver._aws_up(ctx)
    assert ec2.vpc
    restored = Context.read(ctx.directory)
    driver.remove(restored)
    assert not ec2.vpc and not ec2.subnets and not ec2.gateways
    assert restored.state["pending"] is None
    assert not any(restored.state["remaining"].values())


@pytest.mark.parametrize("mode", ["isolated-python", "guest-agent"])
def test_instance_listed_late_is_terminated_before_its_network_goes(trial, mode):
    ctx, ec2 = trial
    use_mode(ctx, mode)
    ec2.fault = "run-instances"
    with pytest.raises(ValueError, match="lost reply"):
        driver._aws_up(ctx)
    ec2.unlisted = 8
    restored = Context.read(ctx.directory)
    driver.remove(restored)
    assert restored.state["vm"] == "i-1"
    assert ec2.instances[0]["State"]["Name"] == "terminated"
    assert not ec2.vpc and not any(restored.state["remaining"].values())
