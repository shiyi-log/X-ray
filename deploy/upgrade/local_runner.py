#!/usr/bin/env python3
"""Execute prepared upgrades for one local OrbStack Compose project."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import http.client
import json
import os
import re
import sqlite3
import subprocess
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

if __package__:
    from .runner import Rejected, Runner, atomic_write, read_regular, version_tuple
else:
    from runner import Rejected, Runner, atomic_write, read_regular, version_tuple

IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
DOCKER_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{1,127}")
DATABASE = "xray.sqlite3"

BACKUP_SQLITE = r"""
import os, sqlite3, sys
from pathlib import Path
from contextlib import closing

source, backup = map(Path, sys.argv[1:])
if source.is_symlink() or not source.is_file():
    raise ValueError("invalid SQLite source")
fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
os.close(fd)
with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
    with closing(sqlite3.connect(backup)) as copy:
        original.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("invalid SQLite backup")
        copy.execute("PRAGMA journal_mode=DELETE").fetchone()
fd = os.open(backup, os.O_RDONLY | os.O_NOFOLLOW)
try:
    os.fsync(fd)
finally:
    os.close(fd)
"""

COPY_SQLITE = r"""
import hashlib, os, shutil, sys
from pathlib import Path

source, target = map(Path, sys.argv[1:3])
if any(target.parent.iterdir()):
    raise ValueError("candidate must be empty")
fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
with source.open("rb") as original, os.fdopen(fd, "wb") as copy:
    shutil.copyfileobj(original, copy)
    copy.flush()
    os.fsync(copy.fileno())
with target.open("rb") as copy:
    if hashlib.file_digest(copy, "sha256").hexdigest() != sys.argv[3]:
        raise ValueError("candidate digest differs")
os.chown(target, 10001, 10001)
os.chown(target.parent, 10001, 10001)
os.chmod(target.parent, 0o700)
"""

VERIFY_WEB = r"""
nginx -t
nginx -g 'daemon off;' &
worker=$!
trap 'kill "$worker" 2>/dev/null || :' EXIT
for attempt in 1 2 3 4 5 6 7 8 9 10; do
    if wget -q -O /dev/null http://127.0.0.1:8080/health/ready &&
        wget -q -O /dev/null http://127.0.0.1:8080/; then
        exit 0
    fi
    sleep 1
done
exit 1
"""


@dataclass(frozen=True)
class Deployment:
    version: str
    backend: str
    frontend: str
    volume: str

    @classmethod
    def from_overlay(cls, data):
        return cls(
            data["x-xray-upgrade-version"], data["services"]["api"]["image"],
            data["services"]["web"]["image"], data["volumes"]["sqlite"]["name"],
        )

    def overlay(self):
        return active_overlay(self.version, self.backend, self.frontend, self.volume)


def active_overlay(version, backend, frontend, volume):
    return {
        "x-xray-upgrade-version": version,
        "services": {
            "storage": {"image": backend},
            "migrate": {"image": backend},
            "api": {"image": backend},
            "web": {"image": frontend},
        },
        "volumes": {"sqlite": {"external": True, "name": volume}},
    }


def save_json(path, value, mode=0o600):
    atomic_write(path, (json.dumps(value, sort_keys=True) + "\n").encode(), mode)


class Docker:
    def __init__(self, config, active=None):
        self.project = config["project"]
        self.port = config.get("loopback_port", 2053)
        self.active = active
        self.command = ["docker", "--context", config["docker_context"]]
        self.compose_command = self.command + [
            "compose", "--project-name", self.project, "--env-file", "/dev/null",
            "--project-directory", config["project_directory"], "--file", config["compose"],
            "--file", config["support_compose"], "--file",
        ]
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("COMPOSE_", "DOCKER_"))
        }
        self.env["XRAY_LOCAL_CONFIG_DIR"] = str(Path(config["compose"]).parent)

    def _run(self, command, *args, failure, capture=False, timeout=150):
        try:
            result = subprocess.run(
                [*command, *map(str, args)], env=self.env, text=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=timeout, check=False,
            )
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            raise Rejected(failure) from exc
        if result.returncode:
            raise Rejected(failure)
        return result.stdout.strip() if capture else None

    def _docker(self, *args, **options):
        return self._run(self.command, *args, **options)

    def _compose(self, overlay, *args, **options):
        return self._run(self.compose_command, overlay, *args, **options)

    def verify_configuration(self, overlay, expected=None):
        # Compose 解析后的秘密配置仅在进程内检验，错误只返回固定码。
        try:
            if expected is None:
                expected = Deployment.from_overlay(json.loads(read_regular(overlay)))
            rendered = json.loads(self._compose(
                overlay, "config", "--format", "json", failure="PREFLIGHT_FAILED",
                capture=True, timeout=20,
            ))
            services = rendered["services"]
            volume = rendered["volumes"]["sqlite"]
            if (
                rendered["name"] != self.project or volume.get("external") is not True
                or volume.get("name") != expected.volume or volume.get("driver_opts")
            ):
                raise Rejected("PREFLIGHT_FAILED")
            for name, image in (
                ("api", expected.backend), ("migrate", expected.backend), ("web", expected.frontend)
            ):
                service = services[name]
                mounts = service.get("volumes") or []
                if (
                    service.get("image") != image or service.get("privileged")
                    or service.get("network_mode") or service.get("devices")
                    or service.get("volumes_from") or service.get("pid") == "host"
                    or any(
                        any(
                            isinstance(mount.get(key), str)
                            and Path(mount[key]).name.endswith("docker.sock")
                            for key in ("source", "target")
                        )
                        for mount in mounts
                    )
                ):
                    raise Rejected("PREFLIGHT_FAILED")
                if name in {"api", "migrate"}:
                    networks = service.get("networks") or {}
                    data = [mount for mount in mounts if mount["target"] == "/data"]
                    if (
                        service.get("ports") or not networks
                        or any(
                            rendered["networks"][network].get("internal") is not True
                            for network in networks
                        )
                        or len(data) != 1 or data[0].get("source") != "sqlite"
                        or data[0].get("type") != "volume" or data[0].get("read_only")
                    ):
                        raise Rejected("PREFLIGHT_FAILED")
                else:
                    ports = service.get("ports") or []
                    if self.port is None and ports:
                        raise Rejected("PREFLIGHT_FAILED")
                    if self.port is not None and (
                        len(ports) != 1 or ports[0].get("host_ip") != "127.0.0.1"
                        or ports[0].get("target") != 8080 or ports[0].get("protocol") != "tcp"
                        or str(ports[0].get("published")) != str(self.port)
                    ):
                        raise Rejected("PREFLIGHT_FAILED")
        except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
            raise Rejected("PREFLIGHT_FAILED") from exc

    def _inspect(self, service):
        fmt = (
            '{{index .Config.Labels "com.docker.compose.project"}}|'
            '{{index .Config.Labels "com.docker.compose.service"}}|{{.Image}}|'
            '{{if .State.Health}}{{.State.Health.Status}}{{end}}|{{json .Mounts}}|'
            '{{json .NetworkSettings.Ports}}'
        )
        value = self._docker(
            "container", "inspect", "--format", fmt, f"{self.project}-{service}-1",
            failure="PREFLIGHT_FAILED", capture=True,
        )
        project, actual_service, image, health, mounts, ports = value.split("|", 5)
        if project != self.project or actual_service != service or health != "healthy":
            raise Rejected("PREFLIGHT_FAILED")
        return image, json.loads(mounts), json.loads(ports)

    def _verify_api(self, expected):
        image, mounts, ports = self._inspect("api")
        database = [mount for mount in mounts if mount["Destination"] == "/data"]
        if (
            image != expected.backend or any(ports.values()) or len(database) != 1
            or database[0].get("Type") != "volume" or database[0].get("Name") != expected.volume
            or database[0].get("RW") is not True
        ):
            raise Rejected("VERIFICATION_FAILED")

    def verify_live(self, expected):
        self._verify_api(expected)
        image, _, ports = self._inspect("web")
        bindings = {key: value for key, value in (ports or {}).items() if value}
        expected_ports = {} if self.port is None else {
            "8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(self.port)}],
        }
        if image != expected.frontend or bindings != expected_ports:
            raise Rejected("VERIFICATION_FAILED")
        try:
            for path in ("/health/ready", "/"):
                if self.port is None:
                    self._docker(
                        "exec", f"{self.project}-web-1", "wget", "-q", "-O", "/dev/null",
                        f"http://127.0.0.1:8080{path}", failure="VERIFICATION_FAILED", timeout=10,
                    )
                    continue
                with closing(
                    http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
                ) as client:
                    client.request("GET", path)
                    response = client.getresponse()
                    if response.status != 200:
                        raise Rejected("VERIFICATION_FAILED")
        except (OSError, http.client.HTTPException) as exc:
            raise Rejected("VERIFICATION_FAILED") from exc

    def preflight(self, old, target):
        self.verify_configuration(self.active, old)
        self.verify_live(old)
        self._inspect("redis")
        active = self._docker(
            "ps", "--filter", f"volume={old.volume}", "--format", "{{.Names}}",
            failure="PREFLIGHT_FAILED", capture=True,
        )
        if active.splitlines() != [f"{self.project}-api-1"]:
            raise Rejected("PREFLIGHT_FAILED")
        if target:
            for image in (target.backend, target.frontend):
                actual = self._docker(
                    "image", "inspect", "--format", "{{.Id}}", image,
                    failure="PREFLIGHT_FAILED", capture=True,
                )
                if actual != image:
                    raise Rejected("PREFLIGHT_FAILED")
            version = self._docker(
                "run", "--rm", "--pull", "never", "--network", "none", "--read-only",
                "--entrypoint", "python", target.backend, "-c",
                "from pathlib import Path; print(Path('/app/VERSION').read_text().strip())",
                failure="PREFLIGHT_FAILED", capture=True,
            )
            if version != target.version:
                raise Rejected("INVALID_RELEASE")

    def stop(self, overlay, service):
        self._compose(overlay, "stop", "--timeout", "30", service, failure="DRAIN_FAILED")

    def _sqlite(self, image, script, mounts, *args):
        command = [
            "run", "--rm", "--pull", "never", "--network", "none", "--read-only",
            "--user", "0:0", "--cap-drop", "ALL", "--cap-add", "DAC_OVERRIDE",
            "--cap-add", "CHOWN", "--cap-add", "FOWNER",
        ]
        for mount in mounts:
            command.extend(("--mount", mount))
        self._docker(
            *command, "--entrypoint", "python", image, "-c", script, *args,
            failure="BACKUP_FAILED", timeout=300,
        )

    def backup(self, old, target, backup):
        if "," in str(backup):
            raise Rejected("BACKUP_FAILED")
        remaining = self._docker(
            "ps", "--filter", f"volume={old.volume}", "--format", "{{.Names}}",
            failure="BACKUP_FAILED", capture=True,
        )
        if remaining:
            raise Rejected("BACKUP_FAILED")
        backup.mkdir(mode=0o700)
        self._sqlite(
            old.backend, BACKUP_SQLITE, [
                f"type=volume,src={old.volume},dst=/source,readonly",
                f"type=bind,src={backup},dst=/backup",
            ], f"/source/{DATABASE}", f"/backup/{DATABASE}",
        )
        path = backup / DATABASE
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
            raise Rejected("BACKUP_FAILED")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise Rejected("BACKUP_FAILED")
        with path.open("rb") as copy:
            digest = hashlib.file_digest(copy, "sha256").hexdigest()
        atomic_write(backup / "SHA256SUMS", f"{digest}  {DATABASE}\n".encode(), 0o600)
        volumes = self._docker("volume", "ls", "-q", failure="BACKUP_FAILED", capture=True)
        if target.volume in volumes.splitlines():
            raise Rejected("BACKUP_FAILED")
        self._docker(
            "volume", "create", "--label", f"xray.local-upgrade.project={self.project}",
            target.volume, failure="BACKUP_FAILED",
        )
        self._sqlite(
            old.backend, COPY_SQLITE, [
                f"type=bind,src={backup},dst=/backup,readonly",
                f"type=volume,src={target.volume},dst=/data",
            ], f"/backup/{DATABASE}", f"/data/{DATABASE}", digest,
        )

    def migrate(self, overlay):
        self.verify_configuration(overlay)
        flags = ("run", "--rm", "--no-deps", "--pull", "never", "migrate")
        self._compose(overlay, *flags, failure="MIGRATION_FAILED", timeout=300)
        self._compose(
            overlay, *flags, "python", "manage.py", "migrate", "--check", "--noinput",
            failure="MIGRATION_FAILED",
        )

    def start(self, overlay, service):
        self.verify_configuration(overlay)
        self._compose(
            overlay, "up", "-d", "--no-deps", "--no-build", "--pull", "never",
            "--wait", "--wait-timeout", "110", service, failure="DEPLOY_FAILED",
        )

    def verify_candidate(self, overlay, target):
        self.verify_configuration(overlay, target)
        self._verify_api(target)
        self._compose(
            overlay, "run", "--rm", "--no-deps", "--pull", "never",
            "--entrypoint", "sh", "web", "-ceu", VERIFY_WEB,
            failure="VERIFICATION_FAILED", timeout=30,
        )


class LocalRunner(Runner):
    def __init__(self, root, config, *, docker=None):
        super().__init__(root, config, root / "active.compose.json", trusted_uid=os.getuid())
        self.active = self.current_version
        self._trusted(root, directory=True)
        self.settings = self._settings()
        self.docker = docker or Docker(self.settings, self.active)

    def _settings(self):
        self._trusted(self.config)
        value = json.loads(read_regular(self.config))
        keys = {"schema_version", "docker_context", "project", "project_directory",
                "compose", "support_compose"}
        if (
            not isinstance(value, dict) or set(value) - {"loopback_port"} != keys
            or value["schema_version"] != 1
        ):
            raise Rejected("PREFLIGHT_FAILED")
        port = value.get("loopback_port", 2053)
        if (
            value["docker_context"] != "orbstack"
            or not DOCKER_NAME.fullmatch(value["project"])
            or not value["project"].startswith(("xray-local-", "xray-upgrade-rehearsal-"))
            or len(value["project"]) > 72
            or (port is not None and (type(port) is not int or not 1024 <= port <= 65535))
        ):
            raise Rejected("PREFLIGHT_FAILED")
        for key in ("project_directory", "compose", "support_compose"):
            path = Path(value[key])
            if not path.is_absolute() or path.resolve() != path:
                raise Rejected("PREFLIGHT_FAILED")
            self._trusted(path, directory=key == "project_directory")
        return value

    def _active(self):
        self._trusted(self.active)
        data = json.loads(read_regular(self.active))
        state = Deployment.from_overlay(data)
        if (
            not IMAGE_ID.fullmatch(state.backend) or not IMAGE_ID.fullmatch(state.frontend)
            or not DOCKER_NAME.fullmatch(state.volume)
            or not state.volume.startswith(self.settings["project"] + "_")
            or data != state.overlay()
        ):
            raise Rejected("PREFLIGHT_FAILED")
        version_tuple(state.version)
        return state

    def _target(self, job, current):
        version = job["version"]
        if version_tuple(version) <= version_tuple(current.version):
            raise Rejected("INVALID_RELEASE")
        self._trusted(self.root / "catalog.json")
        catalog = json.loads(read_regular(self.root / "catalog.json"))
        releases = catalog.get("releases")
        if (
            catalog.get("schema_version") != 1 or not isinstance(releases, list)
            or len(releases) > 100 or not any(
                isinstance(item, dict) and item.get("version") == version for item in releases
            )
        ):
            raise Rejected("INVALID_RELEASE")
        releases_path = self.root / "releases"
        release_path = releases_path / version
        self._trusted(releases_path, directory=True)
        self._trusted(release_path, directory=True)
        manifest_path = release_path / "manifest.json"
        self._trusted(manifest_path)
        manifest = json.loads(read_regular(manifest_path))
        if (
            set(manifest) != {"schema_version", "version", "backend_image", "frontend_image"}
            or manifest["schema_version"] != 1 or manifest["version"] != version
            or not all(
                isinstance(manifest[name], str) and IMAGE_ID.fullmatch(manifest[name])
                for name in ("backend_image", "frontend_image")
            )
        ):
            raise Rejected("RELEASE_UNTRUSTED")
        volume = self.settings["project"] + "_upgrade_" + job["id"].replace("-", "")
        return Deployment(version, manifest["backend_image"], manifest["frontend_image"], volume)

    def _process(self, path):
        job = {"id": path.stem, "version": ""}
        stopped = False
        opened = False
        try:
            job = self._request(path)
            self._validate_time(job)
            self._result(job, "RUNNING", "PREFLIGHT")
            current = self._active()
            original = read_regular(self.active)
            target = self._target(job, current)
            self.docker.preflight(current, target)
            history = self._private_dir("history") / job["id"]
            history.mkdir(mode=0o700)
            save_json(history / "previous.compose.json", current.overlay())
            overlay = history / "candidate.compose.json"
            save_json(overlay, target.overlay())
            self.docker.verify_configuration(overlay, target)
            stopped = True
            self._result(job, "RUNNING", "DRAIN")
            self.docker.stop(self.active, "web")
            self.docker.stop(self.active, "api")
            self._result(job, "RUNNING", "BACKUP")
            self.docker.backup(current, target, history / "backup")
            self._result(job, "RUNNING", "MIGRATE")
            self.docker.migrate(overlay)
            self._result(job, "RUNNING", "DEPLOY")
            self.docker.start(overlay, "api")
            self._result(job, "RUNNING", "VERIFY")
            self.docker.verify_candidate(overlay, target)
            save_json(self.active, target.overlay())
            # 端口一旦尝试开放，回到旧库可能丢掉新写入。保留候选库并等待对账。
            opened = True
            self.docker.start(self.active, "web")
            self.docker.verify_live(target)
            self._result(job, "SUCCEEDED", "COMPLETE")
        except Exception as exc:  # noqa: BLE001
            code = exc.code if isinstance(exc, Rejected) else "UPGRADE_FAILED"
            phase = "ROLLBACK_REQUIRED" if opened else "FAILED"
            if stopped and not opened:
                try:
                    if read_regular(self.active) != original:
                        atomic_write(self.active, original, 0o600)
                    self.docker.start(self.active, "api")
                    self.docker.start(self.active, "web")
                    self.docker.verify_live(current)
                except Exception:  # noqa: BLE001
                    phase = "ROLLBACK_REQUIRED"
            self._result(job, "FAILED", phase, code)

    def tick(self):
        processed = super().tick()
        self._trusted(self.root / "results", directory=True)
        lock_fd = os.open(self.root / ".runner.lock", os.O_RDWR | os.O_NOFOLLOW)
        with os.fdopen(lock_fd, "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return processed
            try:
                self.docker.preflight(self._active(), None)
            except (Rejected, OSError, ValueError, KeyError):
                return processed
            save_json(self.root / "results/runner-ready.json", {
                "schema_version": 1, "checked_at": datetime.now(UTC).isoformat(),
            }, mode=0o644)
        return processed


def main():
    parser = argparse.ArgumentParser(description="Execute locally prepared X-ray upgrades")
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    try:
        if not args.root.is_absolute() or args.root.resolve() != args.root:
            raise Rejected("PREFLIGHT_FAILED")
        while True:
            LocalRunner(args.root, args.config).tick()
            if args.once:
                return 0
            time.sleep(5)
    except Exception:  # noqa: BLE001
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
