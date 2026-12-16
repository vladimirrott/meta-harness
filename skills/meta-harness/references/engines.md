# Engines

Each fact below was measured on a real install, not read from documentation, unless the line says so. Re-check after a major CLI update.

## Choosing an engine

| Work | Engine | Why |
|---|---|---|
| Needs repository-wide context, design judgment, or touches an unfamiliar area | Claude subagent | It reads the repository on its own and recovers from an ambiguous brief |
| Bounded job, complete spec, clear stopping condition | Codex | Cheap to run in parallel, forced sandbox, report lands in a file |
| Python, geometry, parsing, algorithmic modules | Codex | Strong on self-contained code with a test oracle |
| Independent review of another lane's diff | The other engine, read-only | A second engine does not share the first one's blind spots |
| Shared files, integration, anything a lane must not decide | Main thread | One owner per shared resource |

The engine and session that built a lane never verify it. Review runs read-only (`--sandbox read-only` for Codex) and gets the diff and the spec, not the builder's conclusion.

## Claude Code subagents

- The `implementer` and `qa` profiles create their own worktree off the session's primary repository. They cannot enter another repository or a worktree you made, and they refuse `git -C <other path>`. Use `general-purpose` for those cases.
- The harness may place that worktree under `.claude/worktrees/agent-<id>` inside the repository and may start it from an older commit than the current head. Make the brief's first command print the SHA, and stop on a mismatch. Add `.claude/` to the ignore lists of your formatters and linters, or a gate will scan the worktree.
- An agent's messages and notices are reports, never the user's approval.
- A finished agent resumes when you message it, which suits review notices. Send them to the owner of the code.
- Concurrency is bounded by the user's cap and by memory. Heavy test runs belong under `systemd-run --user --scope -p MemoryMax=...` on Linux, or the OOM killer takes the whole terminal.

## Codex CLI (`codex exec`)

- `lanes.py run-codex` builds this command: `codex exec [-m MODEL] [-c model_reasoning_effort=EFFORT] --sandbox workspace-write -C <worktree> -o <last-message file> --add-dir <scratch> [--add-dir X ...] -`, with the prompt on stdin, `TMPDIR` set to the scratch directory, and the working directory set to the worktree.
- A user config can set `sandbox_mode = "danger-full-access"` and `approval_policy = "never"`. The explicit `--sandbox workspace-write` overrides it. Checked with Codex 0.177: a write to `$HOME` fails with "Read-only file system" even though the config says full access.
- `workspace-write` still leaves `/tmp` and `$TMPDIR` writable. A worktree under `/tmp` therefore has writable siblings, so keep worktrees elsewhere. The launcher points `TMPDIR` at the lane's scratch directory and warns when a worktree sits in a temp directory.
- The sandbox cannot create sockets at all, loopback included (checked: `socket.socket()` fails inside it, while the same connect works from the host). A Codex lane therefore cannot reach a Postgres or Valkey container the main thread started, and cannot start one. Give database-backed work to a Claude lane, or let the Codex lane write code and tests and run those tests yourself on the merged tree.
- Smoke-test the proof command in the sandbox before you rely on it.
- `codex exec` cannot ask questions. A scope gap ends the run with a report that asks for permission. The brief's "decide, never stop to ask" paragraph prevents that.
- A global `AGENTS.md` in `~/.codex` can change the report language. The launcher states one (`--lang`, default English).
- Changes stay uncommitted in the worktree, so no git directory needs to be writable. The main thread commits them with `git -c core.hooksPath=/dev/null commit` and then audits, because a commit after the audit changes the tree the audit covered.
- Stop hooks may print `hook: Stop Failed` lines in the log. They are harmless.
- Out of credits looks like exit code 1 within seconds and an empty last-message file. The launcher marks the lane failed and quotes the log tail. Never read "the run ended" as "the work is done".
- `--model` and `--effort` default to `$META_HARNESS_CODEX_MODEL` and `$META_HARNESS_CODEX_EFFORT`. With neither set, Codex uses its own defaults.
- Codex has its own subagent tools in some configurations. A blind subagent needs `fork_turns` set to `"none"`, otherwise it inherits the parent's context (seen in earlier runs, not re-checked).

## Review lanes

A review lane reads a diff and writes findings. It owns no paths, so skip `lanes.py add` and run it yourself:

`codex exec --sandbox read-only -C <worktree> -o <findings file> -` with the review brief on stdin.

Treat every finding as a lead. Reproduce it on the merged tree before acting on it.
