# Lane brief template

Copy this file per lane, fill every field, and delete none. A lane sees only its brief. `lanes.py run-codex` appends a footer with the owned and protected paths, the "decide, never stop to ask" rule, the scratch directory and the report language.

```markdown
# Brief: <lane id>, <one-line goal> (<tracker reference>)

Repository <name>. Worktree <absolute path>, branch <lane/id>, base <sha>.
FIRST COMMAND: `cd <worktree> && pwd && git rev-parse --short HEAD`. Stop and report if the SHA is not <sha>.

## Boundaries

- Write only: <owned globs>. Read anything.
- Never touch: <protected globs>, any other worktree, the main checkout.
- Do not push, merge, open or comment on tracker items, or message anyone.
- Codex lanes: do not commit; leave changes in the worktree.
- Shared resources reserved for you: <migration number, port, database name>.

## Goal

<what to build, in the terms of the tracker item; paste its text in full>

## Read first

<files, line ranges, specs, earlier decisions that apply>

## Rules from the repository

<the agent-rule lines that apply: test policy, style, security, forbidden text, never-weaken-a-test>

## Decisions already made

<so the lane does not reopen them>

## Proof

Run these and report exact counts:
- <command, expected result>
- Negative tests for every trust boundary the lane adds.
- Mutations: at most <n>, only on <named boundaries>. Restore from a pristine copy and compare hashes.

Proofs the sandbox cannot run (containers, databases, network): <list>. Write the tests anyway; the main thread runs them on the merged tree.

## Time box

<minutes>. Check the clock at the start and every 20 minutes. Report when the time ends even if unfinished.

## Decide, never stop to ask

When this brief leaves a choice open, pick the option that keeps you inside your paths and the repository rules. Record it under "Decisions" in the report. Put questions for the owner under "Open questions".

## Report

Branch and commit, or "uncommitted in worktree". What you built. Decisions. Exact test counts. What you did not do. Open questions. Do not claim a check passed that you did not run.
```

## Brief checklist

- Does the brief name every path the lane may write, and nothing broader than needed?
- Does it name each shared resource the lane uses, and does `lanes.py check` agree?
- Could the lane finish without asking anyone? If not, resolve the open point first.
- Is every proof command runnable inside the engine's sandbox, or moved to the main thread?
