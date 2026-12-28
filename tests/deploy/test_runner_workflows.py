import json
from pathlib import Path

import pytest
import yaml


WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
TEMPLATE = WORKFLOWS.parents[1] / "docs/workflow-templates/release.yml"


def _ci_workflow():
    return yaml.load((WORKFLOWS / "ci.yml").read_text(), Loader=yaml.BaseLoader)


def test_only_source_ci_runs_for_pull_requests():
    assert {path.name for path in WORKFLOWS.glob("*.y*ml")} == {
        "ci.yml", "sync-main.yml", "release.yml",
    }
    workflow = _ci_workflow()
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["on"]) == {"pull_request", "push", "workflow_dispatch"}
    assert workflow["on"]["pull_request"] == {"branches": ["main"]}
    assert workflow["on"]["push"] == {"branches": ["main"]}


@pytest.mark.parametrize("job", ["verify", "frontend"])
@pytest.mark.parametrize(
    ("overrides", "self_hosted"),
    [
        ({}, True),
        ({"ref_type": "tag"}, False),
        ({"ref_protected": False}, False),
        ({"ref_name": "Main", "ref_protected": False}, False),
        ({"ref_name": "other"}, False),
        ({"event_name": "pull_request"}, False),
        ({"event_name": "push"}, False),
        ({"repository": "shiyi-log/X-ray"}, False),
        ({"actor": "other"}, False),
    ],
)
def test_ci_routes_only_trusted_default_branch_dispatches_to_cloud(job, overrides, self_hosted):
    context = {
        "repository": "shiyi-work/X-ray",
        "actor": "shiyi-log",
        "event_name": "workflow_dispatch",
        "ref_type": "branch",
        "ref_protected": True,
        "ref_name": "main",
        "event.repository.default_branch": "main",
        **overrides,
    }
    # 按 Actions 的字符串比较规则模拟现有条件，不执行任意工作流表达式。
    runs_on = _ci_workflow()["jobs"][job]["runs-on"]
    guard, separator, routes = runs_on.partition(" && fromJSON(")
    assert separator and guard.startswith("${{ (")
    assert routes == (
        """'["self-hosted", "Linux", "X64", "cloud", "lightsail"]')) """
        """|| fromJSON('["ubuntu-24.04"]') }}"""
    )
    checks = {
        "github.repository == 'shiyi-work/X-ray'": context["repository"].casefold() == "shiyi-work/x-ray",
        "github.actor == 'shiyi-log'": context["actor"].casefold() == "shiyi-log",
        "github.event_name == 'workflow_dispatch'": context["event_name"].casefold() == "workflow_dispatch",
        "github.ref_type == 'branch'": context["ref_type"].casefold() == "branch",
        "github.ref_protected": context["ref_protected"],
        "github.ref_name == github.event.repository.default_branch": (
            context["ref_name"].casefold() == context["event.repository.default_branch"].casefold()
        ),
    }
    clauses = guard.removeprefix("${{ (").split(" && ")
    assert all(checks[clause] for clause in clauses) is self_hosted


def test_ci_discards_checkout_credentials_and_has_no_services():
    for job in _ci_workflow()["jobs"].values():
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


@pytest.mark.parametrize("filename", ["sync-main.yml", "release.yml", TEMPLATE])
def test_no_public_pr_or_mirror_can_request_write_jobs(filename):
    workflow = yaml.load((WORKFLOWS / filename).read_text(), Loader=yaml.BaseLoader)
    assert workflow["permissions"]["contents"] == "read"
    assert workflow["concurrency"]["cancel-in-progress"] == "false"
    assert not set(workflow["on"]) & {"pull_request", "pull_request_target", "workflow_run", "release"}
    for job in workflow["jobs"].values():
        if "needs" not in job:
            for condition in (
                "github.repository == 'shiyi-work/X-ray'",
                "github.repository_id == '1503366856'",
                "github.ref == 'refs/heads/main'",
                "github.ref_protected",
            ):
                assert condition in job["if"]
        if "uses" in job:
            assert job["uses"] == "./.github/workflows/sync-main.yml"
            continue
        assert job["runs-on"] == "ubuntu-24.04"
        for step in job["steps"]:
            action = step.get("uses", "")
            if action:
                assert len(action.split("@")[1]) == 40
            if action.startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] == "false"
                assert step["with"]["ref"] == "${{ github.sha }}"
            if action.startswith("actions/create-github-app-token@"):
                assert job["environment"] == "xray-mirror"
                assert step["with"]["owner"] == "shiyi-log"
                assert step["with"]["repositories"] == "X-ray"
                assert step["with"]["permission-contents"] == "write"
                assert step["with"]["permission-workflows"] == "write"
            assert "${{ inputs." not in step.get("run", "")


@pytest.mark.parametrize(("event", "caller", "authorized", "allowed"), [
    ("push", "sync-main", False, True),
    ("workflow_dispatch", "sync-main", True, True),
    ("workflow_dispatch", "release", True, True),
    ("workflow_call", "release", True, True),
    ("workflow_call", "release", False, False),
    ("workflow_call", "ci", True, False),
    ("workflow_dispatch", "ci", True, False),
    ("workflow_dispatch", "sync-main", False, False),
    ("pull_request", "release", True, False),
])
def test_sync_event_and_caller_allowlist(event, caller, authorized, allowed):
    sync = yaml.load((WORKFLOWS / "sync-main.yml").read_text(), Loader=yaml.BaseLoader)
    guard = sync["jobs"]["sync"]["if"].strip()
    prefix = ("github.repository == 'shiyi-work/X-ray' && github.repository_id == '1503366856' && "
              "github.ref == 'refs/heads/main' && github.ref_protected && ((")
    assert guard.startswith(prefix) and guard.endswith("))")
    values = {
        "github.event_name": event,
        "github.workflow_ref": f"shiyi-work/X-ray/.github/workflows/{caller}.yml@refs/heads/main",
        "github.actor_id": "304774077" if authorized else "0",
        "github.triggering_actor": "shiyi-log" if authorized else "other",
    }
    # Evaluate the allowlist's simple comparisons without executing workflow code.
    def matches(condition):
        field, literal = condition.split(" == ")
        return literal == f"'{values[field]}'"

    clauses = guard[len(prefix):-2].split(") || (")
    assert any(all(matches(test) for test in clause.split(" && ")) for clause in clauses) is allowed


def test_active_preflight_is_read_only_even_if_release_variables_exist():
    raw = (WORKFLOWS / "release.yml").read_text()
    release = yaml.load(raw, Loader=yaml.BaseLoader)
    assert set(release["on"]) == {"workflow_dispatch"}
    assert set(release["on"]["workflow_dispatch"]["inputs"]) == {"tag", "sha"}
    assert release["permissions"] == {"contents": "read"}
    assert set(release["jobs"]) == {"verify"}
    verify = release["jobs"]["verify"]
    assert not {"environment", "permissions", "uses"} & verify.keys()
    assert all(key not in raw for key in ("secrets.", "vars.", "write", "publish", "mirror"))
    checkout, plan = verify["steps"]
    assert checkout["uses"].startswith("actions/checkout@")
    assert plan["run"].strip().splitlines() == [
        'test "$GITHUB_REF" = refs/heads/main',
        'python3 scripts/release_github.py plan --tag "$TAG" --sha "$SHA"',
    ]


def test_sync_triggers_and_inactive_release_template():
    def workflow(name):
        return yaml.load((WORKFLOWS / name).read_text(), Loader=yaml.BaseLoader)

    sync = workflow("sync-main.yml")
    assert sync["on"]["push"] == {"branches": ["main"]}
    assert set(sync["on"]) == {"push", "workflow_dispatch", "workflow_call"}
    assert sync["concurrency"]["group"] == "xray-sync-main"
    release = workflow(TEMPLATE)
    assert set(release["on"]) == {"workflow_dispatch"}
    inputs = release["on"]["workflow_dispatch"]["inputs"]
    assert inputs["mode"]["default"] == "plan"
    assert set(inputs["mode"]["options"]) == {"plan", "publish", "mirror"}
    assert inputs["sha"]["required"] == inputs["tag"]["required"] == "true"
    assert release["concurrency"]["group"] == "xray-release"
    assert "XRAY_RELEASE_ENABLED" in str(release["jobs"]["verify"])
    assert release["jobs"]["publish"]["permissions"] == {"contents": "write"}
    assert release["jobs"]["publish"]["needs"] == "verify"
    assert release["jobs"]["publish"]["environment"] == "xray-release"
    assert release["jobs"]["sync"]["uses"] == "./.github/workflows/sync-main.yml"
    assert "sync" in release["jobs"]["mirror"]["needs"]


def test_no_mirror_or_release_credentials_in_source_jobs():
    source = (WORKFLOWS / "ci.yml").read_text()
    assert "secrets." not in source and "write" not in source
    assert "test_sync_main.py" in source and "test_release_github.py" in source
    for key in ("verify", "frontend"):
        assert "github.repository == 'shiyi-work/X-ray'" in _ci_workflow()["jobs"][key]["if"]


def test_public_mirror_observer_has_no_app_credentials_or_write_path():
    raw = (WORKFLOWS / "sync-main.yml").read_text()
    sync = yaml.load(raw, Loader=yaml.BaseLoader)
    assert sync["permissions"] == {"contents": "read"}
    assert set(sync["jobs"]) == {"sync"}
    job = sync["jobs"]["sync"]
    assert not {"permissions", "environment", "services"} & job.keys()
    assert all(s not in raw for s in ("secrets.", "create-github-app-token", "--apply", "--local", "write"))
    checkout, observe = job["steps"]
    assert checkout["uses"].startswith("actions/checkout@")
    assert observe["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert observe["run"].strip() == "python3 scripts/sync_main.py --wait"


def test_required_source_checks_match_the_organization_main_ruleset():
    jobs = _ci_workflow()["jobs"]
    assert {job["name"] for job in jobs.values()} == {"Python source", "Vue source"}
    for job in jobs.values():
        # pull_request belongs to the base repository, including cross-fork PRs.
        assert job["if"] == (
            "github.repository == 'shiyi-work/X-ray' && github.repository_id == '1503366856'"
        )
        assert "continue-on-error" not in job
        assert all("continue-on-error" not in step for step in job["steps"])
