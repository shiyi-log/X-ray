---
name: xray-manager
description: Maintain the Python/Django and Vue/Vben X-ray manager with audited source and runtime verification.
---

# X-ray Manager

Read [AGENTS.md](../../AGENTS.md), the [project conventions](../../docs/project-conventions.md),
and the append-only [project ledger](../../docs/project-ledger.md) before editing.
The Python/Vue reference is Git commit `ad90a0f4c5d58adab703ecfe25bf268321f5e44a`.

1. Read relevant source, branch, status/diff, toolchain and prior evidence. Inspect ownership before any runtime work.
2. Record scope, exclusions, authorization, assumptions, risks and rollback in the ledger. Preserve current changes and local state.
3. Use a failing focused test for behavior changes and static validation for process changes. Check source boundaries, locks, whitespace and secrets.
4. Use the read-only CI workflow for source verification. Run the historical integration gate only with specific authorization for a fresh, dedicated PostgreSQL/Redis test setup and affected listeners.
5. Record exact commands, exit codes and limitations in the ledger. Append status to the progress record and review the final worktree.

Keep `archive/` and sibling Shop projects out of all task inputs. Do not use previous
database stacks or launch the panel, installer, or Xray during source checks.
Real cloud actions, SSH, public probes, release and production require task-specific
approval. Source restoration does not restore credentials, tokens, databases, security
events or cloud operation state.

Use historical [architecture](references/architecture.md),
[acceptance](references/acceptance.md) and
[versioning and recovery](references/versioning-and-recovery.md) when relevant.
