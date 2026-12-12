# X-ray Repository Instructions

The active application is the Python/Django and Vue/Vben source restored from Git
commit `ad90a0f4c5d58adab703ecfe25bf268321f5e44a` (v0.14.12). Read
[docs/project-conventions.md](docs/project-conventions.md),
[docs/project-ledger.md](docs/project-ledger.md), and
[skills/xray-manager/SKILL.md](skills/xray-manager/SKILL.md) before changes.

## Hard boundaries

- Do not read, import, copy, execute, build, or package `archive/`, Shop, `vue-shop-admin`, or `shop-xray-installer`.
- Preserve user worktree changes, untracked acceptance artifacts, ignored dependencies, processes, listeners, ports, databases, credentials, and browser sessions. Inspect ownership before any runtime action.
- Local database tests use new disposable SQLite databases unless a task specifically approves a dedicated test PostgreSQL setup. Never reuse the old X-ray PostgreSQL/Redis stacks or old application databases.
- Real AWS/SWAS writes, SSH, public probes, production hosts, deletion, static-IP release, and production publication require explicit task-specific authorization. Any AWS work must use Lightsail, never EC2.
- Never expose or persist passwords, private keys, cloud credentials, panel/session/subscription tokens, raw client URIs, cookies, or secret-bearing exception text in source, arguments, logs, URLs, storage, screenshots, reports, or ledgers.
- Source checks must not initialize a panel, run an installer, or launch Xray. CI is source-only with `contents: read`. Keep deployment, release, registry publication, SSH, and real-service workflows disabled.

## Mandatory work contract

1. Read current instructions, conventions, ledger, status/diff, relevant implementation, and toolchain before editing.
2. Define goal, scope, exclusions, assumptions, authorization, risks, and rollback in the append-only ledger.
3. Add a focused test first for behavior changes. For process and documentation changes, run static, source-boundary, and secret checks.
4. Record reads, writes, commands, exact exit codes, skips, limitations, license/source changes, and rollback in `docs/project-ledger.md`. Record gate outcomes in `docs/progress.md` and keep earlier entries as history.
5. Verify with `git diff --check`, focused checks, source-boundary and lockfile verification, and a redacted secret scan. Source checks do not verify database migration, real traffic, browser acceptance, or production.
6. Before finishing, inspect `git status --short --branch`, append the final verification event, and state unrun or blocked gates with files and evidence.

## Git and rollback

- Work directly on the current branch, `main`. Do not create or switch branches, force-push, hard-reset, or clean untracked files.
- Stage only the requested coherent change. Exclude environments, databases, credentials, browser state, runtime artifacts, and unrelated dirty files.
- Source rollback creates no project version, tag, release, or deployment. Keep version and acceptance records as historical evidence unless separately superseded.
- A source rollback never restores databases, credentials, revoked tokens, security events, or cloud-operation state.
