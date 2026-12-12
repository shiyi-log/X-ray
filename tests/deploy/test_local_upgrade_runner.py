from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from deploy.upgrade.local_runner import (
    BACKUP_SQLITE,
    Deployment,
    Docker,
    LocalRunner,
    active_overlay,
)
from deploy.upgrade.runner import Rejected

OLD_BACKEND = "sha256:" + "a" * 64
OLD_FRONTEND = "sha256:" + "b" * 64
NEW_BACKEND = "sha256:" + "c" * 64
NEW_FRONTEND = "sha256:" + "d" * 64
OLD_VOLUME = "xray-local-v0001_sqlite"


def put(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    path.chmod(0o600)


class FakeDocker:
    def __init__(self):
        self.calls = []
        self.fail = ""
        self.opens = 0

    def preflight(self, old, target):
        self.calls.append(("preflight", old.version, target.version if target else None))
        if target is not None:
            assert old.volume == OLD_VOLUME

    def verify_configuration(self, overlay, target):
        self.calls.append(("verify_configuration", overlay.name, target.volume))

    def stop(self, overlay, service):
        self.calls.append(("stop", overlay.name, service))

    def backup(self, old, target, backup):
        self.calls.append(("backup", old.volume, target.volume))
        backup.mkdir(mode=0o700)
        os.chmod(backup, 0o700)

    def migrate(self, overlay):
        self.calls.append(("migrate", overlay.name))
        if self.fail == "migrate":
            raise Rejected("MIGRATION_FAILED")

    def start(self, overlay, service):
        self.calls.append(("start", overlay.name, service))
        if service == "web":
            self.opens += 1
            if self.fail == "web":
                raise Rejected("DEPLOY_FAILED")

    def verify_candidate(self, overlay, target):
        self.calls.append(("verify_candidate", overlay.name, target.volume))
        assert self.opens == 0
        if self.fail == "candidate":
            raise Rejected("VERIFICATION_FAILED")

    def verify_live(self, target):
        self.calls.append(("verify_live", target.version))


@pytest.fixture
def local(tmp_path):
    root = tmp_path / "upgrade"
    for name in ("requests", "results", "releases/0.0.2"):
        (root / name).mkdir(parents=True)
    compose, support = tmp_path / "compose.yml", tmp_path / "support.yml"
    for path in compose, support:
        path.touch(mode=0o600)
    config = root / "local-config.json"
    put(config, {
        "schema_version": 1,
        "docker_context": "orbstack",
        "project": "xray-local-v0001",
        "project_directory": str(tmp_path),
        "compose": str(compose),
        "support_compose": str(support),
    })
    put(root / "catalog.json", {
        "schema_version": 1,
        "releases": [{"version": "0.0.2"}],
    })
    put(root / "releases/0.0.2/manifest.json", {
        "schema_version": 1, "version": "0.0.2",
        "backend_image": NEW_BACKEND, "frontend_image": NEW_FRONTEND,
    })
    put(root / "active.compose.json", active_overlay("0.0.1", OLD_BACKEND, OLD_FRONTEND, OLD_VOLUME))
    docker = FakeDocker()
    return root, LocalRunner(root, config, docker=docker), docker


def queue(root, *, ago=0):
    identifier = str(uuid4())
    put(root / "requests" / f"{identifier}.json", {
        "schema_version": 1, "id": identifier, "version": "0.0.2", "actor_id": "1",
        "created_at": (datetime.now(UTC) - timedelta(seconds=ago)).isoformat(),
    })
    return identifier


def read_result(root, job):
    return json.loads((root / "results" / f"{job}.json").read_text())


def test_sets_heartbeat_and_migrates_a_new_volume_before_opening_ingress(local):
    root, runner, docker = local
    assert runner.tick() == 0
    heartbeat = json.loads((root / "results/runner-ready.json").read_text())
    assert set(heartbeat) == {"schema_version", "checked_at"}
    job = queue(root)
    assert runner.tick() == 1
    new_volume = f"xray-local-v0001_upgrade_{job.replace('-', '')}"
    assert ("backup", OLD_VOLUME, new_volume) in docker.calls
    assert [(call[0], call[2]) for call in docker.calls if call[0] in {"stop", "start"}] == [
        ("stop", "web"), ("stop", "api"), ("start", "api"), ("start", "web"),
    ]
    assert any(call[0] == "verify_candidate" for call in docker.calls)
    assert read_result(root, job)["status"] == "SUCCEEDED"
    assert json.loads((root / "active.compose.json").read_text()) == active_overlay(
        "0.0.2", NEW_BACKEND, NEW_FRONTEND, new_volume,
    )


@pytest.mark.parametrize("phase", ["migrate", "candidate"])
def test_pre_ingress_failure_restores_old_images_without_switching_original_volume(local, phase):
    root, runner, docker = local
    original = (root / "active.compose.json").read_bytes()
    docker.fail = phase
    job = queue(root)
    assert runner.tick() == 1
    assert (root / "active.compose.json").read_bytes() == original
    result = read_result(root, job)
    assert (result["status"], result["phase"]) == ("FAILED", "FAILED")
    assert docker.calls[-4:] == [
        ("start", "active.compose.json", "api"),
        ("start", "active.compose.json", "web"),
        ("verify_live", "0.0.1"),
        ("preflight", "0.0.1", None),
    ]
    assert (root / "history" / job / "backup").is_dir()


def test_post_ingress_failure_retains_candidate_volume_for_reconciliation(local):
    root, runner, docker = local
    docker.fail = "web"
    job = queue(root)
    runner.tick()
    assert read_result(root, job)["phase"] == "ROLLBACK_REQUIRED"
    assert json.loads((root / "active.compose.json").read_text())["x-xray-upgrade-version"] == "0.0.2"
    assert docker.opens == 1
    assert ("verify_live", "0.0.1") not in docker.calls


def test_refuses_stale_requests_and_never_reruns_an_interrupted_job(local):
    root, runner, docker = local
    stale = queue(root, ago=5500)
    assert runner.tick() == 1
    assert read_result(root, stale)["error_code"] == "REQUEST_EXPIRED"
    job = queue(root)
    put(root / "results" / f"{job}.json", read_result(root, stale) | {
        "id": job, "status": "RUNNING",
    })
    assert runner.tick() == 0
    assert read_result(root, job)["error_code"] == "UPGRADE_INTERRUPTED"
    assert not any(call[0] in {"stop", "backup"} for call in docker.calls)


def test_untrusted_release_manifest_never_stops_services(local):
    root, runner, docker = local
    (root / "releases/0.0.2/manifest.json").chmod(0o666)
    job = queue(root)
    assert runner.tick() == 1
    assert read_result(root, job)["error_code"] == "RELEASE_UNTRUSTED"
    assert not any(call[0] in {"stop", "backup"} for call in docker.calls)


def test_sqlite_backup_uses_separate_file_and_leaves_source_unchanged(tmp_path):
    source, backup = tmp_path / "original.sqlite3", tmp_path / "backup.sqlite3"
    with sqlite3.connect(source) as db:
        db.execute("CREATE TABLE metadata (value TEXT)")
        db.execute("INSERT INTO metadata VALUES ('fixture')")
    before = source.read_bytes()
    subprocess.run([sys.executable, "-c", BACKUP_SQLITE, str(source), str(backup)], check=True)
    assert source.read_bytes() == before
    with sqlite3.connect(backup) as db:
        assert db.execute("SELECT value FROM metadata").fetchone() == ("fixture",)
    assert backup.stat().st_mode & 0o777 == 0o600


def test_private_rehearsal_checks_health_without_a_published_port(local, monkeypatch):
    _root, runner, _ = local
    docker = Docker(runner.settings | {"loopback_port": None})
    state = Deployment("0.0.1", OLD_BACKEND, OLD_FRONTEND, OLD_VOLUME)
    calls = []
    monkeypatch.setattr(docker, "_verify_api", lambda current: None)
    monkeypatch.setattr(docker, "_inspect", lambda service: (OLD_FRONTEND, [], {"8080/tcp": None}))
    monkeypatch.setattr(docker, "_docker", lambda *args, **options: calls.append(args))
    docker.verify_live(state)
    assert [call[-1] for call in calls] == [
        "http://127.0.0.1:8080/health/ready", "http://127.0.0.1:8080/",
    ]
    assert all(call[:2] == ("exec", "xray-local-v0001-web-1") for call in calls)
    monkeypatch.setattr(docker, "_inspect", lambda service: (
        OLD_FRONTEND, [], {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "2053"}]},
    ))
    with pytest.raises(Rejected, match="VERIFICATION_FAILED"):
        docker.verify_live(state)


@pytest.mark.parametrize(
    ("service", "change"),
    [
        ("api", {"network_mode": "host"}),
        ("api", {"ports": [{"host_ip": "127.0.0.1", "target": 8000}]}),
        ("api", {"volumes": [{"type": "volume", "source": "another", "target": "/data"}]}),
        ("api", {"networks": {"edge": None}}),
        ("migrate", {"privileged": True}),
        ("migrate", {"network_mode": "host"}),
        ("web", {"ports": [{"host_ip": "0.0.0.0", "target": 8080, "published": "2053"}]}),
        ("web", {"volumes": [{"type": "bind", "source": "/host/docker.sock", "target": "/socket"}]}),
    ],
)
def test_rejects_unsafe_rendered_compose_before_start(local, monkeypatch, service, change):
    root, runner, _ = local
    docker = Docker(runner.settings)
    compose = {
        "name": "xray-local-v0001",
        "volumes": {"sqlite": {"name": OLD_VOLUME, "external": True}},
        "networks": {"backend": {"internal": True}, "edge": {}},
        "services": {
            name: {
                "image": OLD_BACKEND,
                "networks": {"backend": None},
                "volumes": [{"type": "volume", "source": "sqlite", "target": "/data"}],
            }
            for name in ("api", "migrate")
        },
    }
    compose["services"]["web"] = {
        "image": OLD_FRONTEND,
        "ports": [{"host_ip": "127.0.0.1", "target": 8080, "published": "2053", "protocol": "tcp"}],
    }
    calls = []

    def command(overlay, *args, **options):
        calls.append(args)
        return json.dumps(compose)

    monkeypatch.setattr(docker, "_compose", command)
    overlay = root / "active.compose.json"
    docker.verify_configuration(overlay)
    compose["services"][service].update(change)
    with pytest.raises(Rejected, match="PREFLIGHT_FAILED"):
        docker.start(overlay, "web")
    assert calls == [("config", "--format", "json")] * 2
