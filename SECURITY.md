# Security policy

## Scope

meta-harness is a skill plus one standard-library Python script, `skills/meta-harness/scripts/lanes.py`. The script makes no network calls. It runs `git`, and `run-codex` runs the Codex CLI you point it at. Reports that matter most:

- a path glob or lane id that makes the script write outside its ledger, run directory or lane worktree
- a way to pass the audit with a change outside the lane's owned paths
- a way to mark a lane `integrated` without a passing audit of its current tree
- a `run-codex` invocation that runs with a weaker sandbox than `workspace-write`

## Supported versions

Only the latest release receives fixes.

## Reporting a vulnerability

Report privately through a [GitHub security advisory](https://github.com/vladimirrott/meta-harness/security/advisories/new). Do not open a public issue. You will get an acknowledgement within a few days, and credit in the advisory unless you prefer to stay anonymous.
