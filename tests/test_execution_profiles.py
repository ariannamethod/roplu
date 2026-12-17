"""Reviewed profiles and per-run operator choices, with no provider access."""

import json
from pathlib import Path

import pytest

from roplu import providers
from roplu.evidence.records import canonical
from roplu.provisioning import profiles
from roplu.provisioning.core import Context, digest, write
from test_provider_output import RUN, SETTINGS


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected provider call")

    monkeypatch.setattr(Context, "command", forbidden)


@pytest.fixture
def job(tmp_path):
    path = tmp_path / "input.py"
    path.write_bytes(b"assert 1 + 1 == 2\n")
    return path


def prepare(platform, job, **overrides):
    config = dict(SETTINGS[platform], mode="isolated-python", **overrides)
    plan, data = providers.prepare(platform, config, job, 180, "example")
    return plan, data, config


def test_profiles_command_is_offline_and_independent_of_working_directory(
    tmp_path, monkeypatch, capsys
):
    shadow = tmp_path / "profiles-v1.toml"
    shadow.write_text("version = 2")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ROPLU_PROFILES", str(shadow))
    assert providers.main(["--home", str(tmp_path / "state"), "profiles"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data == profiles.catalog()
    assert set(data["vm"]) == set(providers.ISLAND)
    assert data["vm"]["oci"]["os"] == "Canonical Ubuntu"
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize("platform", providers.ISLAND)
def test_new_plan_discloses_profile_and_binds_override(job, platform):
    defaults, _, _ = prepare(platform, job)
    patch = {"subnet_cidr": "192.168.55.32/28"}
    if platform != "gcp-compute":
        patch["network_cidr"] = "192.168.55.0/24"
    if platform == "aws-ec2":
        patch["availability_zone"] = "us-east-1b"
    profile = profiles.catalog()["vm"][platform]
    patch["machine"] = profile["guest_machine"]
    changed, data, config = prepare(platform, job, vm=patch)
    vm = changed["vm"]
    assert patch.items() <= vm.items()
    assert vm["image"] == config["image"]
    assert defaults["vm"]["machine"] == profile["python_machine"]
    assert vm["version"] == 1 and vm["profile_sha256"] == digest(canonical(profile))
    assert changed["config_sha256"] != defaults["config_sha256"]
    assert defaults["test_sha256"] == changed["test_sha256"]
    home = job.parent / "runs"
    with pytest.raises(ValueError, match="review"):
        providers.launch(home, changed, config, data, digest(canonical(defaults)))
    assert not home.exists()
    assert prepare(platform, job)[0] == defaults


@pytest.mark.parametrize(
    "platform, options",
    [
        ("aws-ec2", {"availability_zone": "us-east-2a"}),
        ("aws-ec2", {"network_cidr": "10.1.2.0/24"}),
        ("aws-ec2", {"subnet_cidr": "10.234.117.1/28"}),
        ("aws-ec2", {"subnet_cidr": "10.234.117.0/29"}),
        ("aws-ec2", {"subnet_cidr": "10.234.117.0/255.255.255.240"}),
        ("aws-ec2", {"image_owner": "000000000000"}),
        ("aws-ec2", {"machine": "t3.large"}),
        ("gcp-compute", {"network_cidr": "10.247.239.0/24"}),
        ("gcp-compute", {"subnet_cidr": "127.0.0.0/28"}),
        ("gcp-compute", {"subnet_cidr": "169.254.169.0/28"}),
        ("gcp-compute", {"subnet_cidr": "192.0.2.0/28"}),
        ("gcp-compute", {"subnet_cidr": "2001:db8::/64"}),
        ("gcp-compute", {"image_project": "other"}),
        ("oci", {"availability_zone": "one"}),
        ("oci", {"subnet_cidr": "8.8.8.0/28", "network_cidr": "8.8.8.0/24"}),
        ("oci", {"os": "custom"}),
        ("oci", {"machine": True}),
        ("oci", {"disk_gb": 999}),
        ("oci", None),
        ("oci", []),
    ],
)
def test_reject_unknown_or_unsafe_options(job, platform, options):
    with pytest.raises(ValueError):
        prepare(platform, job, vm=options)


@pytest.mark.parametrize(
    "platform, image",
    [
        ("oci", "Canonical-Ubuntu-24x04-2026.01.01"),
        ("oci", "Canonical-Ubuntu-22.04-2026.01.01"),
        ("gcp-compute", "debian-13-trixie-vlatest"),
        ("aws-ec2", "ami-bad"),
    ],
)
def test_image_family_is_fixed_by_release(platform, image):
    with pytest.raises(ValueError):
        profiles.resolve(
            platform, dict(SETTINGS[platform], image=image, mode="isolated-python")
        )


def test_guest_machine_follows_retained_profile_only():
    for provider in providers.ISLAND:
        cfg = dict(SETTINGS[provider], mode="guest-agent")
        name = profiles.catalog()["vm"][provider]["guest_machine"]
        assert profiles.resolve(provider, cfg)["vm"]["machine"] == name
        with pytest.raises(ValueError):
            profiles.resolve(provider, cfg | {"vm": {"machine": name}})


@pytest.mark.parametrize(
    "before, after",
    [
        ("version = 1", "version = true"),
        ("version = 1", "version = 2"),
        ("disk_gb = 8", "disk_gb = false"),
        ("disk_gb = 8", "unknown = 10"),
        ("image_owner = ", "# image_owner = "),
        ('"t3.micro"', '"extra flags"'),
        ("cpu = 0.25", "cpu = nan"),
        ("[service.fly]", "[service.extra]"),
    ],
)
def test_corrupt_package_cannot_be_used(job, monkeypatch, before, after):
    original = (Path(profiles.__file__).parent / "profiles-v1.toml").read_text()
    assert before in original
    (job.parent / "profiles-v1.toml").write_text(original.replace(before, after))
    monkeypatch.setattr(profiles, "files", lambda _: job.parent)
    with pytest.raises(ValueError):
        prepare("aws-ec2", job)


def test_drift_requires_new_approval_even_if_job_and_config_are_identical(
    job, monkeypatch
):
    first, data, config = prepare("aws-ec2", job)
    raw = (Path(profiles.__file__).parent / "profiles-v1.toml").read_text()
    (job.parent / "profiles-v1.toml").write_text(
        raw.replace('zone_suffix = "a"', 'zone_suffix = "b"')
    )
    monkeypatch.setattr(profiles, "files", lambda _: job.parent)
    second, _, _ = prepare("aws-ec2", job)
    assert first["vm"]["availability_zone"] == "us-east-1a"
    assert second["vm"]["availability_zone"] == "us-east-1b"
    assert first["vm"]["profile_sha256"] != second["vm"]["profile_sha256"]
    assert first["config_sha256"] == second["config_sha256"]
    home = job.parent / "runs"
    with pytest.raises(ValueError, match="review"):
        providers.launch(home, first, config, data, digest(canonical(first)))
    assert not home.exists()


def test_service_fields_are_reviewed_and_cannot_be_forged(job):
    config = {"runtime": "compose-local"}
    plan, data = providers.prepare("defang", config, job, 30, "sample")
    assert plan["service"]["mem_limit"] == "256m"
    home = job.parent / "runs"
    for forged in (
        plan | {"service": plan["service"] | {"cpus": 1}},
        plan | {"vm": None},
        {k: v for k, v in plan.items() if k != "service"},
    ):
        with pytest.raises(ValueError, match="review"):
            providers.launch(home, forged, config, data, digest(canonical(forged)))
    assert not home.exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_cleanup_uses_original_journal_without_loading_profiles(
    job, monkeypatch, legacy
):
    plan, _, config = prepare("aws-ec2", job)
    if legacy:
        del plan["vm"]
    home = job.parent / "runs"
    home.mkdir(mode=0o700)
    path = home / RUN
    path.mkdir()
    key = digest(canonical(dict(platform=plan["platform"], key=plan["key"])))
    write(home / (key + ".run"), RUN.encode())
    ctx = Context(
        "aws-ec2", RUN, config, path, path / "job.py", 180, plan=plan, phase="hold"
    )
    ctx.save()
    monkeypatch.setattr(
        profiles, "catalog", lambda: pytest.fail("cleanup loaded defaults")
    )
    closed = providers.cleanup(home, RUN)
    assert closed.plan == plan and closed.phase == "closed"
    assert providers.cleanup(home, RUN).receipt() == closed.receipt()
    assert closed.receipt()["plan_sha256"] == digest(canonical(plan))
