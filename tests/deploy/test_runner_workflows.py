import json
from pathlib import Path

import yaml


WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def _ci_workflow():
    return yaml.load((WORKFLOWS / "ci.yml").read_text(), Loader=yaml.BaseLoader)


def test_only_source_workflow_is_enabled():
    assert {path.name for path in WORKFLOWS.glob("*.y*ml")} == {"ci.yml"}
    workflow = _ci_workflow()
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["on"]) == {"pull_request", "push", "workflow_dispatch"}
    assert workflow["on"]["push"] == {"branches": ["main"]}


def test_ci_uses_github_hosted_runners_and_discards_checkout_credentials():
    for job in _ci_workflow()["jobs"].values():
        runs_on = job["runs-on"]
        assert isinstance(runs_on, str)
        assert "self-hosted" in runs_on
        assert "Linux" in runs_on
        assert "X64" in runs_on
        assert "cloud" in runs_on
        assert "lightsail" in runs_on
        assert "ubuntu-24.04" in runs_on
        assert "services" not in job
        assert "environment" not in job
        assert "permissions" not in job
        checkout = next(
            step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")
        )
        assert checkout["with"]["persist-credentials"] == "false"


def test_ci_uses_locked_application_dependencies():
    jobs = _ci_workflow()["jobs"]
    backend_commands = "\n".join(step.get("run", "") for step in jobs["verify"]["steps"])
    frontend_commands = "\n".join(step.get("run", "") for step in jobs["frontend"]["steps"])

    assert "uv lock --project backend --check" in backend_commands
    assert "uv sync --project backend --locked" in backend_commands
    assert "pnpm install --frozen-lockfile" in frontend_commands


def test_python_source_allocates_a_fresh_venv_before_sync():
    steps = _ci_workflow()["jobs"]["verify"]["steps"]
    commands = [step.get("run", "") for step in steps]
    sync = next(i for i, script in enumerate(commands) if "uv sync " in script)
    setup = next(script for script in commands[:sync] if "UV_PROJECT_ENVIRONMENT=" in script)
    assert 'workspace=$(mktemp -d "$RUNNER_TEMP/xray-backend.XXXXXXXX")' in setup
    assert 'UV_PROJECT_ENVIRONMENT=%s/venv' in setup
    assert '"$workspace" >> "$GITHUB_ENV"' in setup


def test_frontend_selects_pinned_pnpm_after_node_without_corepack_lookup():
    steps = _ci_workflow()["jobs"]["frontend"]["steps"]
    actions = [step.get("uses", "").split("@")[0] for step in steps]
    node = actions.index("actions/setup-node")
    pnpm = actions.index("pnpm/action-setup")
    install = next(
        i for i, step in enumerate(steps) if "pnpm install --frozen-lockfile" in step.get("run", "")
    )
    assert node < pnpm < install
    assert not steps[node]["with"].get("cache")
    package = json.loads((WORKFLOWS.parents[1] / "frontend/package.json").read_text())
    version = steps[pnpm]["with"]["version"]
    assert f"pnpm@{version}" == package["packageManager"]
    assert f'test "$(pnpm --version)" = "{version}"' in steps[install]["run"]
