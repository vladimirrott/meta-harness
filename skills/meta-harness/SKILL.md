---
name: meta-harness
description: Run several coding agents in parallel from one main thread, mixing Claude Code subagents and Codex CLI runs. The main thread splits the work into lanes that own separate paths, gives each lane its own git worktree, audits every diff, integrates one lane at a time and proves the merged tree. Use when a task holds two or more independent units of work, or when the user asks for parallel agents, lanes, subagents plus Codex, or a meta-harness. Skip single-unit work.
---

# Meta-Harness

The main thread is the integrator. Lanes are workers. A lane report is a claim, not a result: only a check you ran on the merged tree counts.

`scripts/lanes.py` (in this skill's directory) keeps the lane ledger and enforces what a prompt cannot: lanes never overlap, a lane touches only its own paths, a lane is integrated only after an audit of its current tree, and a Codex run uses a forced sandbox. Run `python3 <skill-dir>/scripts/lanes.py --help`. Set `META_HARNESS_LEDGER` to keep one ledger per task. If Patton Protocol is installed, use its mission and report contracts for the brief and report fields; this skill adds partitioning, engines and integration.

## Decide first

- Split only when the task holds two or more units, each with its own write paths and a stopping condition. Otherwise do the work inline and stop reading.
- Cap parallelism at the user's limit, the machine (RAM, CPU, containers) and the engines' credits. Queue the rest as a second wave.
- Read the repository's agent rules and the task text before partitioning. Every rule a lane must obey goes into its brief.

## Loop

PARTITION, BRIEF, LAUNCH, TEND, INTEGRATE, PROVE, CLOSE.

### 1. Partition

- List the units. For each, write the goal, the owned path globs, the shared resources it claims, what it only reads, and its proof command.
- Merge two units that write one path or claim one resource, or order one after the other. Never share a path.
- Reserve shared resources before launch: migration numbers, ports, database names, generated files. The main thread alone changes lockfiles, generated files, CI config and hooks (the ledger's protected list) and regenerates them after integration.
- Pick an engine per lane (`references/engines.md`). Claude subagent for repository-wide context or judgment. Codex for a bounded job with a complete spec, algorithmic or Python-heavy code, or an independent review. The engine and session that built a lane never verify it.
- `lanes.py init`, one `lanes.py add` per lane, then `lanes.py check`. Fix every overlap and claim it reports before going on. An empty ledger fails the check.

### 2. Brief

- Write one brief file per lane from `references/brief-template.md`. The lane cannot see this conversation: put the goal, rules, paths, proof and time box in the file.
- Open with a tree check (`cd <worktree> && pwd && git rev-parse --short HEAD`) and tell the lane to stop on a mismatch.
- Forbid what the lane must not do: push, merge, comment on trackers, message people, touch other worktrees.
- Tell the lane to decide and record, never stop to ask. A Codex run cannot ask. A Claude lane that asks costs a round trip.

### 3. Launch

- `lanes.py start <lane>` creates the worktree and branch from the pinned base. Keep worktrees outside `/tmp`.
- Smoke-test one proof command in the engine's sandbox first. Container runtimes and databases often fail there. A proof the sandbox cannot run moves to INTEGRATE.
- Claude lane: Agent tool, `general-purpose` for an existing worktree or another repository. Record it with `lanes.py set <lane> --state running --agent ID --worktree PATH`.
- Codex lane: `lanes.py run-codex <lane> --brief FILE`, started in the background through the shell tool. It blocks until Codex exits, sets the state and prints the last-message path.
- Start independent lanes in one message so they run together.

### 4. Tend

- Wait for completion events. Do not poll on a timer.
- A process exit is not completion. Read the last message, `git status` in the worktree and the log tail. An out-of-credits Codex run returns in seconds with an empty message.
- Route review, CI and security notices to the lane that owns the code: a message to a Claude lane, a new brief and a new `run-codex` for a Codex lane.
- Answer a lane's scope question in a new brief. A decision that changes scope, cost, money, security or a published surface goes to the user.
- Past its time box, stop the lane by its process or agent id and keep the worktree for salvage.

### 5. Integrate (one lane at a time)

- Commit what the lane left uncommitted onto its lane branch, under the user's identity and the repository's message style, with hooks off (`git -c core.hooksPath=/dev/null commit`): a lane can plant hooks, and you do not run its code here. Commit before the audit, because any later change to the worktree invalidates the audit.
- `lanes.py audit <lane>` must pass: every committed, staged, modified and untracked path inside owned paths, nothing protected, no forbidden commit text. Audit a stopped lane: the audit fails when the tree changes while it runs.
- Apply the lane's commits to the integration branch (`git cherry-pick`, no `-x`). Regenerate the shared files the change implies.
- Re-run the lane's proof on the merged tree, not in its worktree.
- Attack the lane's own claim: mutate the boundary it says it enforces at least twice, expect red, restore from a pristine copy and compare hashes. A guard that never failed has not been shown to work.
- `lanes.py set <lane> --state integrated --evidence "<command>: rc=<code>, <n> passed, sha <sha>"` with one `--evidence` per proof you ran on the merged tree. It refuses without a passing audit of the current tree, a lane with no uncommitted work, every lane commit applied to the repository HEAD (`--allow-unapplied REASON` records an exception such as a hand-resolved conflict) and at least one evidence line.

### 6. Prove

- After the last lane, run the repository's full gate once on the merged tree. Read the test counts; zero selected tests reads as a pass.
- Diff permission and dependency files against the base for silent widening.
- Push only with the user's authorization, once per batch. Check the remote side afterwards.

### 7. Close

- Comment each lane's result on its tracker item only where the user or the task already authorizes you to write. Run `lanes.py clean <lane>` for the lanes this task created, then confirm `git worktree list` and `git branch` hold nothing this task added. Leave branches and worktrees you did not create.
- Write each new trap into the project's agent rules so the next run starts with it.

## Ask the user when

- Two lanes need one path or resource and no order fixes it.
- A lane needs a decision that changes scope, cost, money, security or a published surface.
- Credits or capacity run out mid-wave.
