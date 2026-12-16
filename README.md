<p align="center">
  <img src="assets/logo.svg" alt="meta-harness: three lanes merge into one verified trunk" width="128" height="128">
</p>

<h1 align="center">meta-harness</h1>

<p align="center">Run Claude Code subagents and Codex side by side without collisions.</p>

<p align="center">
  <img src="assets/demo.svg" alt="A terminal session: two lanes are planned and checked, a Codex lane reports, its audit fails on a protected file, the integration is refused, then the audit passes and the lane is integrated." width="820">
</p>

meta-harness is a skill for Claude Code, Codex CLI and any host that reads `SKILL.md`. It makes your main session the integrator of several coding agents that work in parallel, some of them Claude subagents and some of them `codex exec` runs. The skill holds the method. `lanes.py`, a standard-library script, holds the parts a prompt cannot enforce.

## What the script enforces

- **A ledger of lanes.** Each lane has an engine, owned path globs, claimed shared resources and a state.
- **`check`** fails when two lanes can write the same path or claim the same resource, or when a lane owns a protected file such as a lockfile.
- **`start`** creates one worktree and branch per lane from a single pinned base commit, and refuses a lane whose paths overlap another live lane.
- **`run-codex`** runs a Codex lane (one run per lane at a time) in the foreground with `--sandbox workspace-write`, its own temp directory and a timeout, then marks the lane `reported` or `failed`. A run that exits 0 with an empty final message counts as failed.
- **`audit`** compares everything a lane changed (each commit, the staged and unstaged tree, untracked files) with its owned paths, the protected list and your forbidden commit-message patterns. A stray file that a later commit or the working tree undoes still counts. The audit reads the worktree through the repository's own admin directory and without your user or system git config, so a lane that rewrites its `.git` link or names a filter in `.gitattributes` cannot make the audit run a command. It refuses `assume-unchanged` and `skip-worktree` flags, which hide edits from git. It does not look at files that git ignores: those never reach a commit, so they never reach the integration branch.
- **`set --state integrated`** refuses unless the lane's current tree passed an audit (a change after the audit invalidates it), the lane has no uncommitted work, `git cherry` finds every lane commit applied to the repository's HEAD (`--allow-unapplied REASON` records an exception), and you passed `--evidence` with the command, exit code, selected test count and SHA of a proof you ran.
- **Caps** limit how many lanes of one engine run at once.

## Why

Agents that run in parallel fail in a few repeatable ways:

- Two lanes edit one file, or both regenerate the lockfile.
- A Codex run ends in thirty seconds with an empty message because the account is out of credits, and a loop reads "ended" as "done".
- A user config sets Codex to full access, so the sandbox you assumed is not there.
- A lane starts from an older commit and its diff swallows other people's changes.
- A report says the tests passed, and nobody ran them on the merged tree.

The skill's loop answers each one: partition, brief, launch, tend, integrate, prove, close. Read it in [`skills/meta-harness/SKILL.md`](skills/meta-harness/SKILL.md). The engine notes in [`references/engines.md`](skills/meta-harness/references/engines.md) record what was measured on real installs, for example that the Codex `workspace-write` sandbox cannot create a socket, loopback included.

## Install

Requirements: Python 3.9 or newer, git, Linux or macOS (the ledger uses `flock`). Codex lanes need the Codex CLI.

Clone the repository and link the skill into each host:

```bash
git clone https://github.com/vladimirrott/meta-harness ~/src/meta-harness
ln -s ~/src/meta-harness/skills/meta-harness ~/.claude/skills/meta-harness   # Claude Code
ln -s ~/src/meta-harness/skills/meta-harness ~/.agents/skills/meta-harness   # Codex CLI
```

The repository also carries plugin manifests for the Claude Code and Codex plugin marketplaces (`.claude-plugin/`, `.codex-plugin/`). Use one install path per host, or the host loads two copies.

## Use

Ask your agent for parallel work ("split this into lanes and run Claude and Codex on them") and the skill takes over. To drive the script by hand:

```bash
export META_HARNESS_LEDGER=~/work/myrepo.lanes/lanes.json        # keep the ledger outside the repository
L="python3 ~/src/meta-harness/skills/meta-harness/scripts/lanes.py"

$L init --repo ~/work/myrepo --protected package-lock.json --forbid-message 'Co-Authored-By'
$L add api    --engine claude --own 'src/api/**'
$L add worker --engine codex  --own 'src/worker/**' --claim port:5433
$L check                                    # fails on overlap, shared claims, protected paths
$L start worker                             # worktree + branch from the pinned base
$L run-codex worker --brief worker.md       # blocks until Codex exits; background it in your shell tool
$L audit worker                             # diff vs owned paths, protected list, commit text
$L set worker --state integrated --evidence 'pytest: rc=0, 42 passed, sha 1a2b3c4'   # needs a passing audit, committed and applied work
$L clean worker                             # remove the worktree and branch
```

`lanes.py --help` lists every command. `run-codex` reads `--model` and `--effort` from `$META_HARNESS_CODEX_MODEL` and `$META_HARNESS_CODEX_EFFORT` when you leave them out, and falls back to Codex's own defaults.

[`references/brief-template.md`](skills/meta-harness/references/brief-template.md) holds the lane brief: boundaries, goal, rules, proof, time box, and the "decide, never stop to ask" paragraph a headless run needs.

## Limits

- The script does not start Claude subagents. Your host does that through its agent tool, and you record the lane with `lanes.py set`.
- It does not merge or push. Integration stays with the main thread and your own authorization.
- Overlap detection works on globs and leans toward reporting a collision when unsure. Narrow the globs when it flags a false positive.
- The ledger is a process aid, not a security boundary. The checks catch mistakes and drift. A lane that runs as your user outside the Codex sandbox can still edit the ledger and the repository.
- Windows is unsupported.

## Related

Orchestrators such as [Omnigent](https://github.com/omnigent-ai/omnigent), [Agent Orchestrator](https://github.com/OrchestratorInc/agent-orchestrator) and [claude-squad](https://github.com/smtg-ai/claude-squad) run agents inside their own application. meta-harness adds no runtime: the session you already have stays in charge, and the ledger is one JSON file. It pairs with [Patton Protocol](https://github.com/agentsmith-tools/patton-protocol), whose mission and report contracts the skill can use for briefs and reports.

## Development

```bash
python3 -m unittest discover -s test     # 80+ tests, standard library only
python3 scripts/validate_skill.py        # structure and prose checks on the skill
python3 assets/build.py                  # regenerate the logo and demo
git config core.hooksPath .githooks      # run both before every push
```

## License

MIT. See [LICENSE](LICENSE).
