#!/usr/bin/env python3
"""SessionStart hook: inject the standing opening checks, and the queue, for every
coding session.

The opening checks are prose in CLAUDE.md as well, but CLAUDE.md is advisory context
that a model drifts from over a long session. Emitting them as SessionStart
`additionalContext` means the harness puts them in front of the model every time, from
any client.

D2: THE QUEUE. `.claude/queue.json`, if present, lists this repo's open/blocked work
units -- see docs/queue-plan-V0-1.md for the schema and why it exists (prose hand-offs
going mutually stale across repos, in both directions, on 2026-09-08). A unit with an
open PR is live-verified against GitHub with `gh pr view`, because a cached status for a
unit is exactly the staleness bug this file exists to fix. This does not enforce
anything and does not write to the repo -- it reports, the session fixes the file.

A19: THE DISTRIBUTION REGISTER. If `scripts/check_distribution.py` exists -- it does in
dev-process and in no adopting repo, because it is not distributed -- it is run with
`--verify --json` and its answer summarised here. Same reason as the queue: what every
adopting repo carries is recorded in a committed file, and a recorded cross-repo claim is
the staleness bug one layer up unless something re-reads the other repo. This section is
the only thing that does. It prints ONE line when every adopter is current, so the steady
state costs almost nothing.

The logic stays in that script rather than here on purpose. This file is copied verbatim
into every adopting repo by `apply-dev-process`, and the register is a dev-process-only
concern -- inlining it would ship dead code to every project. That is a deliberate,
narrow exception to "a hook is a self-contained single file", which exists because hooks
travel; this shells out to something that does not.

A21: WHERE THIS FILE THINKS IT IS. Repo root used to come from the SessionStart payload's
`cwd` field (or `os.getcwd()`). Both are unreliable: `CLAUDE_PROJECT_DIR` is absent from
the desktop client's tool environment (measured 2026-09-13 -- 20+ other `CLAUDE_*` vars
are set and this one is not), so `${CLAUDE_PROJECT_DIR:-.}` in settings.json falls
through to `.`, and the harness has been observed resetting a session's tracked working
directory mid-session, unprompted, after Bash calls -- which is what the payload's `cwd`
reflects. `__file__` does not drift the way a harness-reported field can, so
`repo_root_of` is now seeded from this file's own location on disk (`hook_directory()`)
instead of the payload. That still can't be a fixed parent count: this file is authored
at `hooks/` here but distributed VERBATIM to `.claude/hooks/` in every adopting repo
(`.claude/rules/distributed-files.md`) -- one level shallower here than everywhere else
it runs. `repo_root_of` already delegates to `git rev-parse --show-toplevel`, which walks
up on its own, so seeding it from `hook_directory()` is correct at both depths without
counting anything. Backported from web-auditor's fork (closed by this change; see
`.claude/distribution.json`'s former exception for hooks/session_start.py) along with the
defensive current-branch read below -- same "don't trust the harness's self-reported
state" motive, applied to a stale VALUE (which branch) rather than a stale PATH.

FAILURE CONTRACT, split in two. The opening checks are unconditional: they cannot fail,
because they do not depend on repo state beyond the current branch (itself read
defensively -- see `_current_branch`). The queue and distribution sections can fail
(missing repo, malformed JSON, no `gh`, a network hiccup) and when they do they fail open
-- the session starts either way -- but *visibly*: a warning lands in
`additionalContext` rather than being swallowed, matching `stop_gate.py`'s "a gate that
has silently stopped running is worse than no gate." Not being able to reach GitHub for
one unit is not an error, only a narrower claim -- that unit is shown as not re-verified
this session rather than folded silently into "still open." This is a deliberate
narrowing of this hook's older claim to be unable to fail meaningfully -- true when this
file only printed a fixed string, and not true the moment it reads external state.

A25: STALENESS. The queue and distribution sections re-verify their own narrow claims (a
unit's PR state, an adopter's blob) against GitHub, but neither says anything if the
checkout THEY are reading from is itself behind `origin/main` -- measured 2026-09-13 (A24):
a session opened with a six-unit queue listing while origin already held seven, because the
checkout was a merge behind and nothing had fetched since. `commits_behind_origin` fetches
`origin/main` and compares it to `HEAD` before either of those sections renders, printing a
warning naming how many commits behind the checkout is. Silence here (no `origin`, offline,
`git` missing) is the common case, not a warning on its own -- only "checked and found
behind" is.

SF1: SIDEBAR FILING. The fourth opening check tells the session which desktop-app sidebar
section to file itself under, named after the project's primary checkout folder
(`project_name`). The hook names the section and the session does the filing, because a
hook cannot call an MCP tool. Plan: docs/sf1-sidebar-filing-plan-V0-1.md.

HK4: THE SIZE BUDGET. The harness keeps at most 10,000 characters of a hook's output; past
that it writes the whole thing to a file and shows the session a 2 KB preview, so the queue
and the work rules never arrive (measured 2026-12-14: 30.3 KB). This file is the one hook
every adopter carries verbatim and `settings.json` is `seed_only`, so the output is bounded
here, in this file, rather than split across registrations that would never reach an adopter.
`OUTPUT_LIMIT` is the whole budget. The opening checks, the work rules and the cloud stamp are
never cut; the distribution section gets at most `DISTRIBUTION_LIMIT`; the queue gets what is
left. Whatever is cut is cut as whole lines and says so ("... and N more"). If the fixed part
alone outgrows the budget, `evaluate` says so in a `systemMessage` instead of cutting it.
Record: docs/doctrine/harness-limits.md, section "HK4".
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime

GH_TIMEOUT_SECONDS = 10

# CC11c: the harness sets this to "true" in a cloud session and leaves it unset locally.
CLOUD_ENV = "CLAUDE_CODE_REMOTE"
UK_ZONE = "Europe/London"

CONFIG_RELATIVE_PATH = os.path.join(".claude", "queue.json")

DISTRIBUTION_CHECKER_RELATIVE_PATH = os.path.join("scripts", "check_distribution.py")

# Generous: the checker makes one GitHub API call per adopter. Measured at 2.9s for six
# adopters on 2026-09-13, and a slow answer is better than a false "not re-verified".
DISTRIBUTION_TIMEOUT_SECONDS = 45

# HK4: the output budget. The harness cap is 10,000 characters (docs/doctrine/cloud-sessions.md);
# 9,500 leaves the same margin as the plugin's own SessionStart hook (`PART_LIMIT`), and the
# self-test also holds the UTF-8 byte count under 10,000 because the dashes are three bytes each.
OUTPUT_LIMIT = 9_500
# The most the distribution section may take, so a red register cannot starve the queue.
DISTRIBUTION_LIMIT = 1_200
# One queue title, and one gate, as shown. The file holds the full text.
TITLE_LIMIT = 100
GATE_LIMIT = 100
# One line of blocked unit ids that share a gate.
GROUP_LINE_LIMIT = 320
# Merged-but-listed units are shown in full up to this many, then counted.
CORRECTIONS_SHOWN = 3
CORRECTION_LIMIT = 240
# Distribution: failure lines shown, how long each may be, and one adopter row.
FAILURES_SHOWN = 2
FAILURE_LINE_LIMIT = 170
ADOPTER_LINE_LIMIT = 150
# A checker error or a queue read error is quoted, but not without a bound.
WARNING_DETAIL_LIMIT = 300

NO_ROOM_NOTICE = (
    "\n\nThe session-start size budget is spent, so this section is not shown. Read it from "
    "the file or run the checker by hand."
)


def _model_check(number: int) -> str:
    return f"""\
{number}. MODEL CHECK. State the model you are running on and whether it fits this task, by \
the routing in "Model routing" of the operating principles you already hold. Say "stay" or \
name the tier to switch to, in one line. You cannot change the model yourself — Pete does, \
with /model."""


def _remote_control_check(number: int) -> str:
    return f"""\
{number}. REMOTE CONTROL. If this session is not already remote-controlled, tell Pete to type \
/remote-control so he can pick the session up from his phone. It is an interactive \
slash command with a confirm dialog — you cannot enable it for him, and there is no \
setting behind it. One line. Skip this line entirely if the session is already \
remote-controlled."""


def _resume_state_check(number: int) -> str:
    return f"""\
{number}. RESUME STATE. If this project has a resume-state memory file, read it before \
planning anything, so you start from the last session's hand-off rather than \
re-deriving it."""


def _work_rules(repo_root: str | None) -> str:
    return f"""\
Then, for the work itself:

- One session = one work unit = one PR. Do not roll a second job into this session; \
when the work unit is done, wrap up.
- Enter plan mode before writing code if the change is multi-file, or touches database \
schema, auth, payments or deploy. Single-file, clearly-scoped changes do not need it.
{_branch_line(repo_root)}
- Once the plan is agreed, commit it into the repo as the branch's first commit, before \
any code. A session can end without warning — credit exhaustion has ended three — and \
wrap-session never runs, so anything held only in the conversation is lost. Plan mode's \
file under ~/.claude/plans/ does not count: it is outside the repo, so a fresh checkout \
and a claude.ai session cannot see it. After committing and pushing it, stop: offer a \
fresh Sonnet session to build it (or print its opening message), unless Pete declines.
- The escalation list (`.claude/rules/dev-process.md`, or CLAUDE.md where a project has not \
taken that file) governs what you do unattended and what stops and asks. Follow it \
literally rather than judging importance case by case.
- Merging to main is the deploy. Never SSH to production to deploy. Merging needs no go \
from Pete where the Flow check says Flow, which is the default; a Gated PR waits for his go.
"""


def _opening_checks(repo_root: str | None, cloud: bool = False) -> str:
    if cloud:
        # A cloud session has no desktop app: no Remote Control to type, no sidebar to file
        # into. Only the two checks that still mean something, renumbered.
        return (
            "Standing session-opening checks for this project. Do these BEFORE your first "
            "substantive action, in your first response, above everything else. Keep the "
            "whole thing to two short lines — it is a preamble, not a report.\n\n"
            + _model_check(1) + "\n\n" + _resume_state_check(2) + "\n\n"
            + _work_rules(repo_root)
        )
    return (
        "Standing session-opening checks for this project. Do these BEFORE your first "
        "substantive action, in your first response, above everything else. Keep the whole "
        "thing to three short lines — it is a preamble, not a report.\n\n"
        + _model_check(1) + "\n\n" + _remote_control_check(2) + "\n\n"
        + _resume_state_check(3) + "\n\n" + _sidebar_line(repo_root) + "\n\n"
        + _work_rules(repo_root)
    )


# ------------------------------------------------------------------ the cloud stamp


def running_in_cloud() -> bool:
    """True in a Claude Code cloud session: the harness sets CLAUDE_CODE_REMOTE=true there and
    leaves it unset locally (docs/doctrine/cloud-sessions.md)."""
    return os.environ.get(CLOUD_ENV) == "true"


def cloud_stamp(now: datetime | None = None) -> str:
    """The first-reply date-and-time instruction, in UK time.

    Locally the plugin's UserPromptSubmit hook gives the model the time of the first prompt;
    the plugin does not load in cloud (CC11b), so the carried SessionStart hook does it, at
    session start. UK time because Pete is in the UK and a container's own clock is UTC. If the
    zone database is missing (a slim container), UTC, labelled as UTC: a wrong zone written as
    the UK's would be worse than an honest one.
    """
    moment = now or datetime.now(UTC)
    try:
        from zoneinfo import ZoneInfo
        moment = moment.astimezone(ZoneInfo(UK_ZONE))
        label = f"UK time, {moment.strftime('%Z')}"
    except Exception:  # noqa: BLE001 -- ZoneInfoNotFoundError, ImportError: either way UTC
        moment = moment.astimezone(UTC)
        label = "UTC"
    return (
        "First reply of this session. Pete's standing rule: the very first line of your "
        "reply is the current date and time to the second, so sessions can be put in "
        f"sequence. It is {moment.strftime('%Y-%m-%d %H:%M:%S')} ({label}, read from the "
        "system clock when the session started). Write it as that first line, above "
        "everything else, including the session-opening preamble. Do this once; do not "
        "repeat it on later turns."
    )


def session_source() -> str | None:
    """The SessionStart `source` (startup, resume, clear, compact) from stdin, or None.

    Read only in a cloud session, so a local session never touches stdin. A compaction
    re-fires SessionStart mid-session, and a "first reply" stamp there would be wrong.
    """
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return None
        payload = json.loads(sys.stdin.read() or "{}")
    except (OSError, ValueError):
        return None
    source = payload.get("source") if isinstance(payload, dict) else None
    return source if isinstance(source, str) else None


class GateError(Exception):
    """A condition the queue reader cannot evaluate. Fails open, with a visible warning."""


# --------------------------------------------------------------------------- git


def hook_directory() -> str:
    """Where THIS file lives on disk, absolute. Isolated to one call site -- same reason
    as `gh_pr_view` -- so a self-test can substitute a fake location without needing a
    real copy of this file sitting there."""
    return os.path.dirname(os.path.abspath(__file__))


def repo_root_of(directory: str) -> str | None:
    """The work tree root containing `directory`, or None if it is not a repository."""
    if not directory or not os.path.isdir(directory):
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", directory, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GH_TIMEOUT_SECONDS,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    out = (proc.stdout or "").strip()
    return out if proc.returncode == 0 and out else None


# ------------------------------------------------------------------------- branch


def _current_branch(repo_root: str | None) -> str | None:
    """Read the real git branch at hook time, so a stale session-start snapshot can't be
    mistaken for it. 2026-07-28 (web-auditor): a session trusted "on main" without
    checking and branched off another session's in-flight work instead. This is what
    would have caught that -- the snapshot was wrong, `git` itself is not."""
    if not repo_root:
        return None
    try:
        result = subprocess.run(
            ["git", "branch", "--show-current"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GH_TIMEOUT_SECONDS,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None
    branch = (result.stdout or "").strip()
    return branch or None


def _branch_line(repo_root: str | None) -> str:
    branch = _current_branch(repo_root)
    if branch is None:
        return (
            "- Could not read the current git branch automatically — run "
            "`git branch --show-current` yourself before branching."
        )
    if branch == "main":
        return "- HEAD is on `main`. Branch off it before editing anything."
    return (
        f"- HEAD is on `{branch}`, not `main` — this tree may be mid-work from a prior "
        "or concurrent session. Do not add commits onto it for a new work unit; branch "
        "off `main` instead (in a separate `git worktree` if another session might "
        "still be using this checkout)."
    )


# ------------------------------------------------------------------------ sidebar


def project_name(repo_root: str | None) -> str | None:
    """The project this checkout belongs to: the folder name of its PRIMARY checkout, or
    None if git cannot say.

    SF1: the desktop app's sidebar has one manual section per project, named exactly after
    the project folder. A worktree (`<repo>/.claude/worktrees/x`, or a sibling such as
    `web-auditor-worktrees/phase-2`) must file under its parent, and its own folder name is
    not that. Every worktree shares the primary checkout's `.git` as its common dir, so the
    parent of `--git-common-dir` is the primary checkout wherever the worktree sits. A
    common dir not named `.git` (a bare repo, a submodule's `.git/modules/<name>`) has no
    primary folder to name, so the answer is None rather than a guess."""
    if not repo_root:
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", repo_root, "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GH_TIMEOUT_SECONDS,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None
    out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not out:
        return None
    # Relative output (".git" in a primary checkout) is relative to the -C directory.
    common_dir = os.path.normpath(os.path.join(repo_root, out))
    if os.path.basename(common_dir) != ".git":
        return None
    return os.path.basename(os.path.dirname(common_dir)) or None


def _sidebar_line(repo_root: str | None) -> str:
    name = project_name(repo_root)
    if name is None:
        return (
            "4. SIDEBAR. Could not work out this project's name automatically, so do not "
            "file this session into a sidebar section."
        )
    # json.dumps quotes the name unambiguously, so a folder name with spaces or quotes
    # cannot be misread as several words or run into the surrounding prose.
    quoted = json.dumps(name, ensure_ascii=False)
    return (
        f"4. SIDEBAR. File this session under the Code-tab sidebar section named exactly "
        f"{quoted}, using the mcp__ccd_sidebar__* tools (load them with ToolSearch if "
        "they are deferred): list_sections; if no section of kind \"manual\" has that "
        "name, create_section with it and then set_view with that section_id and "
        "group_by \"date\"; then move_sessions with session_ids [\"self\"] and that "
        "section_id. Skip this silently if those tools are not available (VS Code, "
        "claude.ai, a routine), or if the move is refused because this session is nested "
        "under another one (it moves with its parent). Say nothing about it in the "
        "preamble unless it failed for another reason."
    )


# ------------------------------------------------------------------------ budget


def clip(text: str, limit: int) -> str:
    """`text` cut to at most `limit` characters, ending in an ellipsis when it was cut."""
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:max(limit, 0)]
    return text[: limit - 1].rstrip() + "…"


def fit_lines(lines: list[str], limit: int, notice: str) -> str:
    """The lines joined by newlines, at most `limit` characters, cut only between lines.

    Lines are kept in order while they fit. When some do not, the text ends with `notice`,
    which must hold `{n}` (the number of lines left out). The notice is reserved room before
    each line is accepted, so the result never exceeds `limit` -- unless the notice alone does,
    in which case it is clipped and no line is shown. No line is ever cut part way.
    """
    joined_length = sum(len(line) for line in lines) + max(len(lines) - 1, 0)
    if joined_length <= limit:
        return "\n".join(lines)

    kept: list[str] = []
    used = 0
    for index, line in enumerate(lines):
        left_out = len(lines) - index - 1
        added = used + len(line) + (1 if kept else 0)
        if added + 1 + len(notice.format(n=left_out)) > limit:
            break
        kept.append(line)
        used = added
    left_out = len(lines) - len(kept)
    return clip("\n".join([*kept, notice.format(n=left_out)]), max(limit, 0))


# ---------------------------------------------------------------------- staleness


def commits_behind_origin(repo_root: str) -> int | None:
    """How many commits `origin/main` has that HEAD lacks, or None if this could not be
    determined -- no `origin` remote, offline, `git` missing, or a timeout. None is the
    common case for a throwaway or air-gapped checkout, not an error.

    Fetches `origin/main` first so the comparison is live rather than however stale the
    last fetch (this session's, another session's, or an IDE's) happened to leave the
    local remote-tracking ref -- the exact gap A24 hit (2026-09-13): a checkout can sit
    behind origin for as long as nothing else happens to fetch it, and the queue/
    distribution sections below have no way to know that on their own. A fetch only
    updates `refs/remotes/origin/main` and `FETCH_HEAD` inside `.git` -- it does not touch
    the working tree or any tracked file, so it does not conflict with this file's "does
    not write to the repo" claim above, which is about tracked/working-tree state.

    The fetch's own exit code is not checked before running `rev-list`: if the fetch
    fails, `rev-list` still runs against whatever `origin/main` was already cached, which
    is strictly better than reporting nothing at all.

    Isolated to one call site -- same reason as `gh_pr_view` -- so a self-test can
    replace exactly this function without depending on a real network fetch.
    """
    try:
        subprocess.run(
            ["git", "-C", repo_root, "fetch", "origin", "main", "--quiet"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GH_TIMEOUT_SECONDS,
        )
        proc = subprocess.run(
            ["git", "-C", repo_root, "rev-list", "--count", "HEAD..origin/main"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GH_TIMEOUT_SECONDS,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None
    out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not out.isdigit():
        return None
    return int(out)


def render_staleness_section(repo_root: str) -> str:
    """'' when the checkout is current with `origin/main` or this cannot be determined
    (no origin remote, offline, git missing -- not itself a problem), one line when it is
    behind. Never raises."""
    behind = commits_behind_origin(repo_root)
    if not behind:
        return ""
    plural = "s" if behind != 1 else ""
    return (
        f"\n\nSTALENESS WARNING: this checkout is {behind} commit{plural} behind "
        "origin/main. The queue and distribution sections below may be stale -- "
        "`git pull` before trusting them."
    )


# ------------------------------------------------------------------------- queue


def load_queue(repo_root: str) -> dict:
    """Read `.claude/queue.json`. Absent file means no queue yet -- not an error."""
    path = os.path.join(repo_root, CONFIG_RELATIVE_PATH)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise GateError(f"{CONFIG_RELATIVE_PATH} could not be read: {exc}") from exc
    if not isinstance(data, dict):
        raise GateError(f"{CONFIG_RELATIVE_PATH} must contain a JSON object")
    return data


def gh_pr_view(pr: int | str, repo: str) -> subprocess.CompletedProcess | None:
    """Run `gh pr view --json state,mergedAt`, or None if it could not be run at all.

    Isolated to one call site -- not because the logic is complex, but so a self-test
    can replace exactly this function and exercise `verify_unit`'s parsing for real,
    without needing a `gh` look-alike on PATH. (A batch-file stub would not even be
    found: Windows' CreateProcess only auto-appends `.exe` to an extension-less name,
    not `.bat`/`.cmd`, so `subprocess.run(["gh", ...])` would silently miss it there.)
    """
    try:
        return subprocess.run(
            ["gh", "pr", "view", str(pr), "--repo", str(repo), "--json", "state,mergedAt"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GH_TIMEOUT_SECONDS,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None


def verify_unit(unit: dict) -> dict:
    """Live-check a unit's PR against GitHub.

    Returns {"applicable": bool, "checked": bool, "merged": bool, "merged_at": str|None}.
    `applicable` is False for a unit with no PR yet -- nothing to verify. `checked` is
    False for every failure mode (no `gh`, no auth, a timeout, a bad response) -- all of
    them a pass, never a block, and reported as "not re-verified" rather than silently
    folded into "still open."
    """
    pr = unit.get("pr")
    if not pr:
        return {"applicable": False, "checked": False, "merged": False, "merged_at": None}

    repo = unit.get("repo")
    if not repo:
        return {"applicable": True, "checked": False, "merged": False, "merged_at": None}

    proc = gh_pr_view(pr, repo)
    if proc is None or proc.returncode != 0:
        return {"applicable": True, "checked": False, "merged": False, "merged_at": None}

    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return {"applicable": True, "checked": False, "merged": False, "merged_at": None}

    merged_at = data.get("mergedAt") if isinstance(data, dict) else None
    return {"applicable": True, "checked": True, "merged": bool(merged_at), "merged_at": merged_at}


def _gates_of(unit: dict) -> list[str]:
    """The unit's `gated_on` as a list of strings, whatever shape the file gave it."""
    gated_on = unit.get("gated_on")
    if isinstance(gated_on, str):
        return [gated_on]
    if not isinstance(gated_on, list):
        return []
    return [str(gate) for gate in gated_on]


def _blocked_group_line(gate: str, ids: list[str]) -> str:
    """One line for every blocked unit held by the same gate: the ids, no titles. The ids are
    cut with a count rather than letting one very common gate run the line on."""
    prefix = f"- blocked [{gate}]: "
    shown: list[str] = []
    length = len(prefix)
    for index, uid in enumerate(ids):
        cost = len(uid) + (2 if shown else 0)
        if shown and length + cost > GROUP_LINE_LIMIT:
            return prefix + ", ".join(shown) + f", … and {len(ids) - index} more"
        shown.append(uid)
        length += cost
    return prefix + ", ".join(shown)


def _corrections_block(corrections: list[tuple[str, str]]) -> str:
    """The 'queue.json disagrees with GitHub' lines, capped. A wrong queue is worse than a
    short one, so these are budgeted before the unit lines are."""
    if not corrections:
        return ""
    lines = [
        "",
        "STALE — verified against GitHub just now, queue.json disagrees. Fix "
        "before treating this list as current:",
    ]
    lines.extend(f"- {clip(text, CORRECTION_LIMIT)}" for _, text in corrections[:CORRECTIONS_SHOWN])
    rest = corrections[CORRECTIONS_SHOWN:]
    if rest:
        ids = ", ".join(uid for uid, _ in rest)
        more = f"- … and {len(rest)} more merged but still listed: {ids}"
        lines.append(clip(more, CORRECTION_LIMIT))
    return "\n" + "\n".join(lines)


def render_queue_section(repo_root: str, limit: int) -> str:
    """The 'Queue' block appended to `additionalContext`, at most `limit` characters, or ''
    when there is nothing to show. Never raises -- a read failure becomes a visible warning
    line instead.

    HK4: open units keep one line each, title clipped. Blocked units -- most of them held by
    the same gate -- are grouped by gate, ids only; the file has every title. Every unit with
    a PR is still checked against GitHub, blocked or not. Lines are cut from the end, so the
    blocked groups go first, and the cut says how many lines it left out."""
    try:
        queue = load_queue(repo_root)
    except GateError as exc:
        return (
            f"\n\nQUEUE WARNING: {clip(str(exc), WARNING_DETAIL_LIMIT)}. Session starting "
            "anyway; the queue is not available this turn -- fix .claude/queue.json before "
            "trusting it."
        )

    units = queue.get("units")
    if not isinstance(units, list) or not units:
        return ""
    if limit < len(NO_ROOM_NOTICE):
        return NO_ROOM_NOTICE

    open_lines: list[str] = []
    blocked: dict[str, list[str]] = {}
    corrections: list[tuple[str, str]] = []
    for unit in units:
        if not isinstance(unit, dict):
            continue
        uid = str(unit.get("id", "?"))
        status = unit.get("status", "?")
        gates = _gates_of(unit)

        result = verify_unit(unit)
        note = ""
        if result["applicable"] and not result["checked"]:
            note = " (not re-verified this session — gh unavailable)"

        if status == "blocked":
            gate = "gated on " + clip(", ".join(gates), GATE_LIMIT) if gates else "no gate recorded"
            blocked.setdefault(gate, []).append(uid + note)
        else:
            gate = f" [gated on {clip(', '.join(gates), GATE_LIMIT)}]" if gates else ""
            title = clip(str(unit.get("title", "")), TITLE_LIMIT)
            open_lines.append(f"- {uid} ({status}){gate}: {title}{note}")

        if result["checked"] and result["merged"]:
            corrections.append((uid, (
                f"{uid} (PR #{unit.get('pr')}, {unit.get('repo')}) shows "
                f"mergedAt={result['merged_at']} on GitHub but {CONFIG_RELATIVE_PATH} "
                f"still lists it as {status}. Remove it before relying on this list."
            )))

    unit_lines = open_lines + [_blocked_group_line(gate, ids) for gate, ids in blocked.items()]
    head = (
        f"\n\nQueue ({CONFIG_RELATIVE_PATH} — open units one line each, blocked units "
        "grouped by gate with titles left out; the file has every title):"
    )
    tail = _corrections_block(corrections)
    body = ""
    if unit_lines:
        body = "\n" + fit_lines(
            unit_lines,
            limit - len(head) - 1 - len(tail),
            "- … and {n} more lines left out to fit the session-start size limit: "
            "read .claude/queue.json",
        )
    return head + body + tail


# ------------------------------------------------------------------ distribution


def run_distribution_check(repo_root: str) -> subprocess.CompletedProcess | None:
    """Run the distribution checker with `--verify --json`, or None if it could not run.

    Isolated to one call site for the same reason as `gh_pr_view`: a self-test can replace
    exactly this function and exercise the parsing below for real, without a look-alike
    script on disk or a network call.
    """
    checker = os.path.join(repo_root, DISTRIBUTION_CHECKER_RELATIVE_PATH)
    try:
        return subprocess.run(
            [sys.executable, checker, "--verify", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=DISTRIBUTION_TIMEOUT_SECONDS,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None


def render_distribution_section(repo_root: str, limit: int) -> str:
    """The 'Distribution' block, at most `limit` characters, or '' when this repo does not
    carry the checker.

    Never raises. One line when every adopter is current, because this runs at the start
    of every session in this repo and the opening context cost is the thing Track A exists
    to hold down. HK4: when the register is red it is a summary -- the adopters that fit, and
    the first few failures with a count -- because a stale checkout once produced 111 failure
    lines (19 KB) and pushed the whole output past the harness cap. `--verify` has them all.
    """
    if not os.path.isfile(os.path.join(repo_root, DISTRIBUTION_CHECKER_RELATIVE_PATH)):
        return ""

    proc = run_distribution_check(repo_root)
    if proc is None:
        return (
            "\n\nDISTRIBUTION WARNING: scripts/check_distribution.py could not be run. "
            "What each adopting repo carries is not re-verified this session."
        )

    try:
        report = json.loads(proc.stdout)
    except ValueError:
        return (
            "\n\nDISTRIBUTION WARNING: scripts/check_distribution.py returned output this "
            "hook could not parse. Run it by hand before trusting the register."
        )
    if not isinstance(report, dict):
        return "\n\nDISTRIBUTION WARNING: the distribution report was not a JSON object."
    if report.get("error"):
        return (
            f"\n\nDISTRIBUTION WARNING: {clip(str(report['error']), WARNING_DETAIL_LIMIT)} "
            "-- .claude/distribution.json is not usable this session."
        )

    adopters = report.get("adopters") or []
    unreachable = report.get("unreachable") or []
    failures = report.get("failures") or []

    drifting = [
        adopter for adopter in adopters
        if adopter.get("behind") or adopter.get("forked") or adopter.get("unrecorded")
    ]

    verified = "verified against GitHub just now"
    if unreachable:
        verified = f"{len(report.get('verified') or [])} of {len(adopters)} read from GitHub"

    if not drifting and not failures:
        return (
            f"\n\nDistribution: all {len(adopters)} adopting repos carry canonical "
            f"({verified})."
        )
    if limit < len(NO_ROOM_NOTICE):
        return NO_ROOM_NOTICE

    head = (
        f"\n\nDistribution ({len(drifting)} of {len(adopters)} adopting repos behind "
        f"canonical — {verified}):"
    )

    adopter_lines = []
    for adopter in drifting:
        parts = []
        for label in ("behind", "forked", "unrecorded"):
            if adopter.get(label):
                parts.append(f"{len(adopter[label])} {label}")
        units = ", ".join(adopter.get("outstanding") or []) or "nothing queued"
        adopter_lines.append(clip(
            f"- {adopter.get('repo', '?')}: {', '.join(parts)} [{units}]", ADOPTER_LINE_LIMIT
        ))

    tail = ""
    if failures:
        # A36: these failures come from --verify, which CI does not run (it runs the plain,
        # offline check), so CI can be green while this is red. Saying "CI is red too"
        # misled a planning brief on 2026-10-10.
        lines = [
            "",
            "REGISTER INCONSISTENT — scripts/check_distribution.py --verify is red. CI runs "
            "it without --verify, so CI here may still be green; do not read one as the "
            "other. Fix it before re-seeding anything:",
        ]
        lines.extend(
            f"- {clip(str(failure).strip(), FAILURE_LINE_LIMIT)}"
            for failure in failures[:FAILURES_SHOWN]
        )
        if len(failures) > FAILURES_SHOWN:
            lines.append(
                f"- … and {len(failures) - FAILURES_SHOWN} more: run `python "
                "scripts/check_distribution.py --verify` for all of them"
            )
        tail = "\n" + "\n".join(lines)

    body = ""
    if adopter_lines:
        body = "\n" + fit_lines(
            adopter_lines,
            limit - len(head) - 1 - len(tail),
            "- … and {n} more adopting repos: run `python scripts/check_distribution.py "
            "--verify`",
        )
    return head + body + tail


def evaluate() -> dict:
    """Build the SessionStart output. Always returns a document -- never fails closed.

    HK4: the opening checks (and the cloud stamp) are laid down first and never cut. The
    distribution section is then bounded by `DISTRIBUTION_LIMIT`, and the queue gets whatever
    is left of `OUTPUT_LIMIT`. They are shown queue first, distribution second.
    """
    repo_root = repo_root_of(hook_directory())
    cloud = running_in_cloud()
    context = _opening_checks(repo_root, cloud=cloud)
    if cloud and session_source() != "compact":
        # First, because past the harness's 10,000-character cap only the start survives.
        context = cloud_stamp() + "\n\n" + context

    if repo_root:
        context += render_staleness_section(repo_root)
        distribution = render_distribution_section(
            repo_root, min(DISTRIBUTION_LIMIT, OUTPUT_LIMIT - len(context))
        )
        queue = render_queue_section(repo_root, OUTPUT_LIMIT - len(context) - len(distribution))
        context += queue + distribution

    document = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": context,
        }
    }
    if len(context) > OUTPUT_LIMIT:
        # Only the fixed part can do this. Say so rather than let the harness cut the tail unseen.
        document["systemMessage"] = (
            f"Session-start context is {len(context)} characters, over its {OUTPUT_LIMIT} "
            "budget: the harness keeps only a 2 KB preview of anything past 10,000. The opening "
            "checks have grown too long; shorten them in hooks/session_start.py."
        )
    return document


def main() -> None:
    print(json.dumps(evaluate()))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Never let a hook failure stop a session from starting.
        sys.exit(0)
