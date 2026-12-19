# Development process rules

Carried verbatim from dev-process: never edit this copy, the daily sync replaces it.
Project facts and project-only rules are in this project's `CLAUDE.md`, which may add
stops but never remove one. Everything here is committed, so it applies from any client.
This file holds the rules of the code work channel: the process rules below, and the code
half of Pete's standing instructions (code quality, testing, session shape), moved here from
`.claude/rules/operating-principles.md` (WC2). Pete's instructions that hold for any work
(the work channel, talking to him, model routing, the Next-Action Line) stay there, carried
the same way; they are not repeated here.

## The deploy contract

**Merging to `main` is the deploy.** CI runs lint and the full suite on every pull
request; on merge it runs them again and then deploys. There is no manual deploy step
and no reason to SSH to production. See `DEPLOY.md` — that file is the single source of
truth, and if it ever disagrees with `.github/workflows/ci.yml`, the workflow is right
and the doc is the bug.

Merging needs no go from Pete where the Flow check says Flow (`docs/flow-and-programmes.md`),
the default in every project: an absent `.claude/autonomy.json` reads as on (NW1). Where
`"merge": "github"` is set the GitHub-side workflow merges it and the session never does;
otherwise the session merges its own PR once the check says Flow, CI is green and
`pr-adversary` returns APPROVE (the desktop merge). A Gated PR waits for Pete's go.

## Escalation list

The point of this list is that unattended work has *known bounds*, rather than depending
on a case-by-case judgement about what counts as important. Follow it literally.

**Proceed without asking:**

- Read anything in the repo.
- Write and edit code, tests and docs within the session's agreed work unit.
- Run the test suite, the linter, and local database migrations.
- Restart the local dev server.
- Create a branch, commit locally, push the session branch, open the pull request.
- Create a git worktree for this session instead of reusing a shared checkout.
- Install a dependency that is already pinned in the project's lockfile or manifest.
- At wrap-session, the dev-dashboard refresh exactly as its Step 2d specifies (path,
  `collect.py`, `render.py`, `publish.py`, clean `main` only, `publish.py` sends
  `out/index.html` and `out/health.json` only). Not "an action against production" for the list below; nothing
  else in dev-dashboard or on `devdash.goyande.ai` is covered.

**Stop and ask:**

- Adding a third-party dependency the approved plan does not name.
- Anything touching payments, secrets, or a spend cap.
- Deleting data, or a destructive migration.
- Anything that sends a message to a real person (email, SMS, social post, notification).
- Deleting or rewriting an existing test.
- Work outside the agreed scope of this session: queue it and carry on, don't absorb it.
- Pushing straight to `main` and force-pushing — and the same actions taken through the
  GitHub MCP server rather than a shell (`push_files`, `create_or_update_file`,
  `delete_file` against `main`). Reaching for a different tool does not make it a different
  action.
- Merging a pull request the Flow check says is Gated (`gh pr merge`, `merge_pull_request`,
  `set_auto_merge`).
- Committing onto `main` or `master`, in this repo or any other.
- Any git-mutating command against a checkout this session is not rooted in — another
  repo's, or this repo's own primary tree when the session is in a worktree.
- Logging on to production, or a deploy in a project without the deploy switch (merging
  where `"deploys": "flow"` is set is an ordinary merge).
- Changing CI/CD configuration.
- Reading or rotating a secret.

`.claude/hooks/guard_ship.py`, a PreToolUse hook, watches for the git and production
items above — merging, pushing to a protected branch, force-pushing, writing history onto
a protected branch (`commit`, `merge`, `cherry-pick`, `revert`, `rebase`, `pull`) or
force-moving one (`branch -f`/`-M`, `checkout -B`, `switch -C`), `update-ref` on any
branch, the history writers plus `reset`, `checkout`/`switch`, `restore`, `stash` and
`clean` in someone else's primary checkout, running the deploy script by hand, and SSH to
production. It resolves the repo the command actually targets, so a `cd` or `git -C` into
another project is covered too; when the shell decides the target (an unknown variable,
`$(…)`), it asks. It also covers the GitHub MCP equivalents by tool name —
`merge_pull_request` always, and `push_files`/`create_or_update_file`/`delete_file` when
the target branch is `main` or absent — and the desktop app's own `set_auto_merge`, when
it is enabling auto-merge rather than disabling it — which is why its `settings.json`
matcher names those tools alongside `Bash`. Change the two together; a tool the matcher
omits never invokes the hook at all. Not covered: `reset` on your own protected branch
(the routine sync), deleting a branch, `add`/`rm`/`mv`/`apply` in another checkout, and
any merge path that is neither a shell command nor one of those five MCP tools — your
client may have its own. **It warns, it does not block**: measured,
it fires and names the repo, branch and reason as a visible message in both auto-accept
and manual permission modes, but in an auto-accept permission mode the action proceeds
regardless of the `ask` it returns. Treat its message as a cue to stop yourself, not as
something that stops for you. Changing CI config and handling secrets are on you to stop
for; no hook can recognise them from a command line.

**What reaches Pete.** An item reaches Pete only if it needs something only he has (a key, a
login, a decision on his money, people or brand, a merge go on a Gated PR) or is on the
Always-Pete list (`docs/doctrine/flow-and-programmes.md`). Everything else Claude decides and
records. Write the ask in the unit's `gated_on` as `Pete: <one-line ask>`, and put Claude's
recommended answer in that row's `default`, so he can answer "default". A unit parked by a
programme carries `parked by <who, date>`: the board counts it once and never lists it as an ask.

## Autonomy: the build loop

Flow, Gated and programmes are defined once, in `docs/flow-and-programmes.md`, which is
carried verbatim: never edit it or restate it here. Before every merge the build loop runs
`python scripts/check_autonomy.py --unit <id> --pr <n> --permission-mode <mode>`, the mode
being what `get_session("self")` reports as `permissionMode`, never one typed in the prompt
(a failed call or any mode but `auto` is Gated). ship-it's session form is `--session
--pr <n>` (same mode rule). A gate on another project is only the `rollout:` form.

## Concurrent sessions

One working tree per session — never run two sessions against the same checkout. Verify
`git branch --show-current` before branching; the session-start snapshot can be stale if
another session moved the tree since it was taken. Use `git worktree add -b <branch>
<sibling-path> main`. What a fresh worktree needs beyond the checkout itself —
dependency installs, `.env`, local data directories — is project-specific; see
"Project-specific rules" in this project's `CLAUDE.md`.

This holds for **every** repo a session touches, not only this one. Needing a commit in
another project means `git worktree add` in that project too, or handing the work to a
session already rooted there. Branching inside another repo's primary checkout is not
enough: the tree itself is what a concurrent session is using.

## LLM features

Any feature that sends a prompt to an LLM follows `docs/llm-features.md`: prompts visible
and admin-editable with versions, every call logged, evals where the output matters. A plan
that adds or changes an LLM call says how it meets that file.

## Verifying work: standing rules

- Tests: a script decides, not judgement. While building, run
  `python scripts/check_push_scope.py --answer --working` and act on its line, with this
  project's test command: `none` runs nothing (a docs or plan session, where the map lists
  those files); `targeted <paths>` runs those paths; `full`, an empty line, a non-zero exit
  or anything else runs the full suite. Where the map says `local: "targeted"` the full
  suite runs once, in CI, never by hand; with `local: "full"` (the default) a `targeted`
  answer runs it too. After a red run, re-run only what failed. A red test is a real
  regression, not noise.
  A green run is evidence only for files a test reads. For each changed file, name what
  reads it (a test, a checker, the harness, or nothing), run that checker, and report it
  as the evidence; if nothing automated reads a file, say so. Record:
  `docs/doctrine/verifying-your-own-work.md` (dev-process).
- After writing a file, check its size on disk is non-zero and roughly what you meant.
  A failed write leaves an empty file, and two empty files compare equal — so a diff or
  a checksum against another artefact reports success. That has happened here.
- Write files with the Write tool, not by piping their contents into a Bash command.
  Heredocs themselves are byte-exact; it is the inline command that truncates once it
  gets long, which leaves the heredoc unterminated and bash running the body as code.
  Measured: 478 b inline fine, 21 KB inline failed, the same 21 KB run from a file
  round-tripped exactly. So the fix is the Write tool, not avoiding heredocs.
- Environment: `python scripts/check_environment.py --report` — line endings matching
  the index, and text I/O with an explicit encoding. Enforced by the pre-push hook.

## What belongs in CLAUDE.md

Rules that must hold in every session, and nothing else. CLAUDE.md is loaded eagerly —
it is in the context window before the session does anything and re-sent on every turn,
so every kilobyte in it is charged to every session for as long as it stays.

Records go elsewhere: why a decision was made, what a work unit measured, the live case
a rule was written against, all belong in `docs/doctrine/<topic>.md`, indexed by
`docs/doctrine/README.md` and read on demand. When you add a rule to CLAUDE.md, add its
record there and link to it — do not write the record in CLAUDE.md.

The ceiling is enforced. `.claude/context-budget.json` holds it, and
`scripts/check_context_budget.py` fails the push and the CI run when CLAUDE.md exceeds
it. Check where you stand at any time:

```bash
python scripts/check_context_budget.py --report
```

Raising the ceiling is allowed but deliberate: edit `max_bytes` and say why in the
commit message. If you find yourself wanting to, the answer is almost always that
something in CLAUDE.md is a record rather than a rule.

## Next-Action Line in code sessions

The two bullets of the Next-Action Line (`.claude/rules/operating-principles.md`) that only a code session meets.
- Flow: when the next step is a merge or ship step and the Flow check says Flow (the default), take it instead of offering it (`docs/doctrine/flow-and-programmes.md`; the "Always Pete" list still stops Flow and becomes a button). Wrap and next-session chaining stay buttons.
- Wrap-up trigger. When the session's agreed work unit is finished — its PR has merged and no session it started is still working, or Pete says "pause" — the next-action line is "Wrap up now: run wrap-session". While the PR is open and waiting on Pete, the line is the next ship-it step (the merge go), not a wrap; while a session it started is still working, it is to wait for that session: a wrap before the merge passes the baton, and the go then lands in a session that has already closed. The one-line reason goes earlier in the body, not on that line. Do this without being asked; Pete should never have to prompt for it. Any further work offered after that point goes on the project queue as a unit, and I say so when I offer it; do not propose new-session cards for follow-ups. Exceptions: the HS2 build hand-off, and a session Pete asks for. A follow-up Pete explicitly asks for in the same session is allowed, but the wrap-up line returns as soon as that is done. Every baton and `start_session` brief carries `Unit: <ID>` (or `Unit: none`) as its second line; a session whose unit another session holds stops and says where. (SQ1, SQ5, `docs/doctrine/session-chain.md` in the dev-process repo.)

## Planning

Enter plan mode before writing code when the change is multi-file, or touches database
schema, auth, payments or deploy. Single-file, clearly-scoped changes are the exception to
"Before Building Anything" (`.claude/rules/operating-principles.md`): they do not need it —
state the understanding and approach in a sentence or two and go.

Once the plan is agreed, commit it into the repo as the branch's first commit, before any
code. A session can end without warning, and when it does `wrap-session` never runs and
the hand-off is never written — anything held only in the conversation is lost. Plan
mode's file under `~/.claude/plans/` does not count: it is outside the repo, so a fresh
checkout and a claude.ai session cannot see it.

Size each unit, or each part of a plan, to one session: a session starts at about 110k
tokens and hands off at 300k. The plan names what each part reads; a part that will not
fit is split, and the last part's session opens the pull request.

## Code Quality
- Write commercial-grade code: robust, maintainable, well-structured, appropriately commented.
- Handle errors explicitly. Do not swallow exceptions or return silent failures.
- Validate inputs. Assume data arriving from outside is untrusted.
- Write code that is readable by another developer who didn't write it.
- Avoid clever one-liners that sacrifice readability. Clarity beats brevity.
- Do not leave TODO comments as a substitute for doing the work.
- Use consistent naming conventions throughout. Follow the conventions already in the project if they exist.
- Write functions that do one thing. Keep them short and testable.
- Never repeat logic. If something is used twice, it should be a function.
- Python and PHP each have a rules file, `.claude/rules/python.md` and `.claude/rules/php.md`, which arrives when you open a file of that type. If you are about to write one and have not seen the file this session, open it.

## Security-Sensitive Code
Moved to `.claude/rules/security-sensitive-code.md`, which arrives when you open backend or web source. If you are writing a route, an outbound request built from user input, a paid API call or a redirect, and you have not seen that file this session, open it.

## Testing & Verification
- Write tests for non-trivial logic unless explicitly told not to.
- Tell me what you have tested and how, not just that it "should work".
- If something cannot be tested without additional infrastructure, say so.
- Do not claim code works unless you have traced through the logic yourself.
- Tests that touch a real DB or HTTP route have their own rule: `.claude/rules/test-side-effects.md`, which arrives when you open a test file. The short version: block the external-side-effect choke point before the first assertion, not per-test.
- Before handing off to me for manual/browser verification (i.e. right before telling me to go test something), restart the local dev server first — stop it if it's running, then start it fresh — rather than assuming a live process has picked up the change. Find the right command/port from the project's own dev-server config (e.g. `.claude/launch.json`); it varies per project (web-auditor uses port 8000). Don't just start-if-not-running: a stale process serving old code is the specific failure mode this guards against.
- Local ports: before giving or writing any command, config or doc that names a local port (the dev server, a database connection, or a port a container publishes), read it from `PORTS.md` on the dev-process repo's origin/main (`git show origin/main:PORTS.md` if the checkout is behind). Never quote a port from memory or from a project file alone. If a project's config disagrees with `PORTS.md`, say so. Never pick or change a port without editing that file first. Record: `docs/doctrine/local-ports.md` in the dev-process repo.
- A hook that fires a second time on something believed wrong is a defect: name its cause or queue a fix. A standing ruling to ignore it holds only while a named fix unit is open.

## Session shape

The shape of every coding session: one session = one work unit = one PR. Session start (model check, Remote Control, resume state) → plan → build → test → optional `progress-review` → `ship-it` → `wrap-session`. Merging to `main` is the deploy; never SSH to production to deploy it. Merging needs no go from me where the Flow check says Flow, the default (`docs/doctrine/flow-and-programmes.md`); a Gated PR and the Always-Pete list still wait for me.

**A plan-mode plan is built by a fresh Sonnet session.** When a unit needed plan mode (multi-file, schema, auth, payments, deploy): once the plan is agreed, committed as the branch's first commit and pushed, the planning session stops and writes no code. In the desktop app it offers a session card titled `<ID> build` (fresh context, Sonnet, same worktree, branch and PR; brief starts `Build <ID> from <plan path>.`). Elsewhere it prints the next session's opening message, first line `Model: Sonnet`. Pete may decline and build in place. A single-file, clearly scoped unit carries on in one session. Record: `docs/doctrine/plan-build-handoff.md` in the dev-process repo (HS2).

When the work unit is done, wrap up rather than starting the next job in the same thread.

Wrap only after the PR has merged and no session you started is still working, or Pete says "pause", or past 200k of context when the session hands its own unit to a fresh session on the same branch (a same-unit continuation, SQ8: `docs/doctrine/session-chain.md` in dev-process); offer no Wrap, archive or reopen button before then. The wrap prints the next session's
opening message in full in the reply, first line `Model: <tier>`, never only a file path. In
the desktop app the end-of-turn box's first button is `go`; on `go`, pressed or typed, call
`start_session` with that text unchanged, its model and a title naming the unit. VS Code and
claude.ai have no `start_session`: print only. Once the next-session prompt is written the
session is closed: answer questions only, except starting that session on `go`, until Pete
types `reopen this session`. On the phone, `/clear` then `go` runs the printed next session in
this session, on a fresh branch off main; for "one session, one unit", a `/clear` starts a new
session. Record: NP2, ST3d, `docs/doctrine/session-chain.md` in dev-process. A
side session (its brief starts `Role: side of <parent>`) ships its PR and reports back
without wrapping; put follow-ups on the queue rather than starting sessions for them.

## Project Awareness
- Before making changes, read the relevant existing code to understand patterns already in use.
- Match the existing code style of the project unless asked to change it.
- A dependency the agreed plan does not name stops and asks, with why it is needed; one it names does not.
- Do not modify files outside the scope of the current task. Put out-of-scope finds on the project queue and carry on.

## Other Recommendations
Do not add logging, analytics, feature flags, internationalisation, or any other infrastructure
unless it is part of the brief. Ask first if you think something is genuinely needed.
Exception: logging every LLM call is part of any LLM feature (docs/llm-features.md in the project).
