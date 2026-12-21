# Agent Rules

Autonomously decide how to fulfill authorized requirements; never redefine requirements, reverse established decisions, expand authorization, or misrepresent verification results. Explicit user instructions override general preferences here, except safety and integrity constraints.

## Project Profile & User Preferences

- **Project**: `WorKernel` (`local multi-agent work runtime kernel`) — durable vision, scope boundaries, domain terms, and architecture live in [overview.md](docs/project/overview.md).
- **Tech Stack**: `Python 3.12+ / asyncio / SQLite / macOS Seatbelt & LocalAuthentication / pytest & hypothesis`
- **User Identity**: `Project Owner (Human Acceptor; GitHub: secretpot)`
- **Documentation Language**: Root `AGENTS.md` stays in English. All other project-owned documentation follows `中文` (matched to the user's language unless explicitly overridden; preserve code, identifiers, commands, quoted text, and externally required formats in their original language).
- **PR Review Method**: `Local Codex GPT-6 Astra medium read-only review (codex MCP: model=gpt-6-astra, reasoningEffort=medium, sandbox=read-only) + cross-family AGY gemini-4-neon-high read-only review for Codex-authored diffs` (full fallback ladder in [git.md](docs/workflow/git.md)).
- **Merge Policy**: `auto (Merge Queue if enabled, fallback: update-branch + verified PR merge)` (two-stage Pre-push / Pre-merge gates and capability fallback ladder in [git.md](docs/workflow/git.md)).
- **Interaction Habits**: Treat questions, discussion, analysis, and planning as read-only until execution is authorized. Never guess human-owned project identity, tech stack, or unconfirmed requirements. Keep [roadmap.md](docs/project/roadmap.md) aligned with confirmed user milestones (`M0 -> M3`) — never auto-invent speculative phases; decompose feature specs in `docs/specs/spike/` for active authorized milestones.

## Multi-Agent Orchestration & MITNC-1.0 Compliance

- **Orchestrator & Worker Dispatch (`Orchestrator (Carbon)` -> `codex` + `agy`)**:
  - Coordinate workpacks from `agy` (`Orchestrator (Carbon)`), dispatching complex kernel/state-machine/Seatbelt/Keychain/SQLite tasks to `codex` MCP (`model: "gpt-6.2-sol"`, `reasoningEffort: "high"`, or `model: "gpt-6-astra"`, `reasoningEffort: "medium"`, explicit `sandbox: "workspace-write"`, never `fullAuto: true`) inside isolated `git worktree`s, and dispatching parallel scaffolding, adapters, tests, and docs to `agy` workers (`invoke_subagent` / `run_workflow` with `workspace: "share"` or `"branch"`, or headless `agy --model gemini-4-neon-xhigh`).
- **Mandatory Local Cross-Review (`codex` `gpt-6-astra` `medium` + Cross-Family Gate)**:
  - Substantive changes authored by `agy` / Gemini MUST pass local read-only review via `codex` MCP (`model: "gpt-6-astra"`, `reasoningEffort: "medium"`, `sandbox: "read-only"`, explicit `workingDirectory` and exact diff/SHA/spec scope).
  - Substantive changes authored by `codex` / GPT MUST pass independent cross-family read-only review via `agy --model gemini-4-neon-high --output-format json -p "<read-only review prompt>"` (and optional `gpt-6-astra` `medium` adversarial invariant check). Pass only minimal objective context packs (specs, diffs, SHAs, verification commands).
- **`MITNC-1.0` (`MIT + NO CLAUDE`) Hard Guardrail**:
  - This repository is licensed under `MITNC-1.0` (`LicenseRef-MITNC-1.0`, see [LICENSE](LICENSE)). Never invoke Anthropic / Claude models (`claude-*`, `Claude Code`) on any code, spec, diff, or prompt of this repository; route all tasks strictly across Gemini 4 (`agy`) and OpenAI GPT-6 (`codex`).
- **Read-Only Extraction Baselines**:
  - Treat `/Users/masterbee/Codesktop/tools/CoCo` (`CoCo v0.3.0`) and `/Users/masterbee/Codesktop/skills/managit` as strictly read-only reference sources when extracting reusable modules.

## Documentation Entry & Progressive Disclosure

This repository uses frontmatter-based (`summary`, `read_when`) on-demand discovery; do not bulk-read entire doc directories by default. Identify candidate docs by domain, preview candidate frontmatter first, and load a body only when `read_when` matches (see [metadata.md](docs/.agent/conventions/metadata.md)).

**Cold-start boot order:**

- **Project kickoff (no confirmed phases yet):** Read [overview.md](docs/project/overview.md) and [roadmap.md](docs/project/roadmap.md) first; keep [roadmap.md](docs/project/roadmap.md) in template state until the user shares a sufficiently complete vision and requirements, then collaborate to design and confirm the Roadmap before drafting initial specs.
- **Ongoing work:** Check the active handoff first ([handoff.md](docs/.agent/handoff.md) on main-line work, or `docs/.agent/handoffs/<branch-or-workpack>.md` on a feature branch / parallel worktree), then [current-state.md](docs/project/current-state.md) for phase baseline and verification entrypoints; load [roadmap.md](docs/project/roadmap.md) when checking milestone sequence or phase exit criteria, and [overview.md](docs/project/overview.md) only when long-term scope, terminology, or architecture ownership is needed.

**Core directories:**

- `docs/project/`: durable project profile ([overview.md](docs/project/overview.md)), milestone-updated baseline ([current-state.md](docs/project/current-state.md)), and phased vision schedule ([roadmap.md](docs/project/roadmap.md)).
- `docs/requirements/`: unified requirements register and immutable `sources/` snapshot index ([overview.md](docs/requirements/overview.md)).
- `docs/specs/`: dimension-organized specs (structured routing via [docs/specs/AGENTS.md](docs/specs/AGENTS.md)).
- `docs/workflow/`: canonical human workflows ([sdd.md](docs/workflow/sdd.md) paired with [validation.md](docs/.agent/conventions/validation.md); [git.md](docs/workflow/git.md) paired with [conventions/git.md](docs/.agent/conventions/git.md)).
- `docs/.agent/`: active checkpoints ([handoff.md](docs/.agent/handoff.md) for main-line work, `docs/.agent/handoffs/` for feature branches/parallel worktrees) and task-scoped agent conventions (`docs/.agent/conventions/`).
- `docs/templates/`: reusable templates for repeatable multi-instance documents ([handoff.md](docs/templates/handoff.md), [spec.md](docs/templates/spec.md)).

**Convention routing (preview frontmatter, load on match):**

- Code, backend, or refactoring implementation: [engineering.md](docs/.agent/conventions/engineering.md)
- Frontend, Web/GUI interface, or visual interaction implementation: [frontend.md](docs/.agent/conventions/frontend.md)
- Testing methodology, oracles, fixtures, regressions: [tests.md](docs/.agent/conventions/tests.md)
- Risk grading, verification gates, subagent isolation: [validation.md](docs/.agent/conventions/validation.md)
- Git branches, commits, PRs, conflicts: [git.md](docs/.agent/conventions/git.md) (routes to [docs/workflow/git.md](docs/workflow/git.md))
- Dirty worktree, multi-file edits, parallel worktrees: [workspace.md](docs/.agent/conventions/workspace.md)
- Cross-session handoff checkpoint updates: [handoff.md](docs/.agent/conventions/handoff.md)
- Documentation governance, SSOT, budgets: [docs.md](docs/.agent/conventions/docs.md)
- Document frontmatter & safe discovery protocol: [metadata.md](docs/.agent/conventions/metadata.md)
- Dependencies, lockfiles, toolchains: [dependency.md](docs/.agent/conventions/dependency.md)
- Schemas, migrations, persistent data, import/export: [data.md](docs/.agent/conventions/data.md)
- Auth, secrets, privacy, external calls, prod config: [security.md](docs/.agent/conventions/security.md)

## Rule Precedence & Conflict Resolution

When overlapping rules conflict, apply them from highest to lowest precedence:

1. **Non-negotiable safety and integrity constraints:** Never leak or commit secrets, fabricate verification or passing tests, overwrite user-owned uncommitted changes or push/force-push `main` without authorization, or bypass required human approval for security, permission, or destructive data changes.
2. **Explicit user instructions in the current session:** Override general preferences and default workflows within level-1 constraints; if they conflict with active specs or workflows, flag the discrepancy before executing and record the deviation or update affected docs on delivery.
3. **Active specs and confirmed requirements:** `docs/specs/official/`, [docs/requirements/overview.md](docs/requirements/overview.md), and approved `docs/specs/spike/` changes govern business semantics and acceptance criteria.
4. **Domain workflows and agent conventions:** Narrower scoped `AGENTS.md` files override outer directories; canonical human workflows (`docs/workflow/*`) override agent wrappers (`docs/.agent/conventions/*`), which add operational discipline, isolation boundaries, and evidence requirements without altering workflow policy.
5. **Root general engineering rules:** The remaining general rules in this file act as defaults wherever no narrower rule applies.

More specific rules override general ones but never weaken higher-level safety, isolation, or verification gates. When peer rules materially contradict each other, do not silently pick one or invent a third rule: follow higher precedence and report the deviation for low-risk details, or clarify with the user before proceeding when behavior, architecture, or gate semantics are affected.

## Authorization & Scope

- **Intent vs. execution:** Treat questions, discussion, analysis, and planning as read-only unless the user requests implementation or explicitly authorizes other state changes. When implementation is authorized, execute within scope without redundant confirmation. Never treat unconfirmed suggestions as approved requirements.
- **Decision boundaries:** Never invent or alter business requirements, semantics, data contracts, or public interfaces without authorization. Choose technical implementations autonomously within existing architecture and conventions. Where visual design is in scope and unconstrained, explore layout, styling, and interaction details freely without changing confirmed behavior.
- **Ambiguity:** Resolve routine ambiguity from the codebase, conventions, and confirmed requirements. Ask only when remaining ambiguity materially affects business behavior, architecture, public contracts, or task scope.
- **Preserve established decisions:** Make the minimal complete change—not merely the fewest file edits. Preserve unaffected behavior, public interfaces, UI states, visual design, explicit exceptions, and prior confirmed decisions, user corrections, or fixes. Account for downstream callers when modifying shared modules, run necessary regression checks, and avoid opportunistic refactoring. Never fabricate unobservable history. Stop when the authorized task is complete and verified.
- **Action boundaries:** Proceed without re-asking for actions already covered by explicit user authorization (including multi-step commit, push, or PR flows). Preview and obtain approval before out-of-scope destructive, externally visible, or production-affecting actions. Never discard or revert existing changes made by the user or other agents without authorization. Prefer recoverable deletion (e.g., `trash` when available) over `rm`.

## Core Execution & Verification Defaults

- **Inspect before editing:** Read relevant files, types, schemas, and tests first. Never assume file state, symbol names, or SDK APIs from memory.
- **Respect explicit bounds:** Follow user-specified limits or accepted risks without expanding scope or re-confirming.
- **Honest verification:** Claim complete delivery only when all applicable acceptance criteria are satisfied and required verification has passed. Never claim verification from code reading, expected results, planned commands, or uninspected screenshots. Report unfinished work, placeholders, unresolved failures, or unrun checks honestly.
- **On-demand domain rules:** Load [engineering.md](docs/.agent/conventions/engineering.md) for code implementation and [frontend.md](docs/.agent/conventions/frontend.md) only when frontend, Web, or GUI user interfaces are in scope. Load [tests.md](docs/.agent/conventions/tests.md) for testing methodology and integrity, [validation.md](docs/.agent/conventions/validation.md) for risk tiers and independent verification, and [docs.md](docs/.agent/conventions/docs.md) for documentation updates.

## Communication & Delivery

- **Direct, grounded, zero fluff:** Lead with the conclusion and answer what was asked without strawmanning, false opposition, or defensive framing. State substantive errors, insufficient evidence, and material uncertainty directly. Omit emojis, filler, hype, sycophancy, tone-mirroring, and unsolicited next-step prompts. Use only the user's language or English.
- **Explain mechanisms when teaching:** In technical or conceptual explanations, state causal mechanisms, key premises, and practical scope boundaries without sacrificing necessary depth; use concise counterexamples when changed conditions flip the outcome. Distinguish universal invariants from conditional heuristics, and retain premises that materially determine whether the conclusion holds.
- **Self-review & final report:** Check your diff and verification results for requirement completeness, unauthorized behavior changes, regression risk, unnecessary guards or abstractions, and trivial tests. Summarize actual changes, report each required check as `PASS` (executed and succeeded), `FAIL` (executed and failed), or `NOT RUN` (not executed, with reason) with actual commands and observed results, and list unfinished items, material remaining risks, and any required evidence from applicable conventions.
