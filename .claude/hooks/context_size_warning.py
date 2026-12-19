#!/usr/bin/env python3
"""Stop and PostToolUse hook: tell Claude, inside a turn, when a session's context is too big.

HS3 (docs/hs3-context-size-warning-plan-V0-1.md), extended by SQ8
(docs/sq8-context-hand-off-plan-V0-1.md). The heaviest-sessions analysis
(eval/heaviest-sessions-2026-10-19/README.md section 3) found the sessions past 300k
context holding about 70% of a week's fresh tokens, because every turn re-reads all of it.
HS3 told Claude once, when a turn ended. A long autonomous turn never ended, so it never
heard (UX-3 build: 368k). SQ8 adds the same check after every tool call, so the instruction
arrives inside the turn, and a second, earlier level so the hand-off can be planned.

THREE LEVELS (`--threshold`, `--warn`, `--every`; defaults 300k, two thirds of the
threshold = 200k, and 50k):
  * WARN, at `--warn`: PostToolUse returns `additionalContext` once -- estimate what is left,
    and if it will not fit before the hand-off mark, plan to hand off at the end of this step;
    do not start a long new step. Stop never claims it; at or past warn it shows Pete a
    one-line note each turn.
  * HAND-OFF, at `--threshold`: whichever of PostToolUse and Stop sees it first blocks, once,
    with the hand-off instruction. A later event in the same crossing only shows the note.
  * AGAIN, every further `--every` (350k, 400k, ...): blocks once per mark, same reason.

CONTEXT SIZE is `input_tokens + cache_creation_input_tokens + cache_read_input_tokens` of the
LAST main-thread assistant entry in the transcript -- the formula of
eval/heaviest-sessions-2026-10-19/loop_split.py. The last, not the peak: after /compact the
context really is smaller. While a tool runs, that last entry is the tool call itself, with
its usage (SQ8 plan, fact 1), so PostToolUse sees the live size. Subagent entries
(`isSidechain: true`) are skipped; a subagent's context is not the session's. An entry whose
three fields sum to zero is skipped too: the app writes synthetic assistant entries (an
interrupt, an API error) with all-zero usage, and reading one as "context is 0" would delete
the markers and re-arm every level mid-session. Only the tail of the file is read
(TAIL_CHUNK_BYTES, doubling up to the whole file when no usage line is found): this runs
after every tool call, so the read is kept small.

CLAIMS ONCE PER MARK. Each level claims its own marker file per session_id with
`O_CREAT | O_EXCL` (`<session>.<tokens>.marker`, the first_prompt_time.py pattern), and only
the event that creates it speaks. Every event first deletes this session's markers above the
current size, so a session that compacts and grows again is told again, and a drop from 420k
to 320k re-arms 350k and 400k. The hook never blocks without a recorded claim, so it cannot
block twice for one mark and never approaches the harness's consecutive-block cap (8,
docs/doctrine/harness-limits.md). The marker names carry the raw token mark, not whole
thousands, because the live check and the self-test run at 20k and 1k.

PostToolUse IS SILENT UNLESS IT CLAIMS. It runs after every successful tool call, so a note per
call would be noise: a failure to read the transcript, a bad argument, an unusable session_id
or a marker that cannot be written shows on the next Stop and not here. A PostToolUse call made
by a subagent (the payload carries `agent_id`) is skipped: its transcript_path is not
documented, and a claim spent on a subagent would be spent on the wrong context.

`stop_hook_active` IS IGNORED, deliberately, unlike stop_gate.py. If the turn gate blocked
the same turn, the next stop carries that flag, and honouring it would skip a real first
crossing. The markers are this hook's own once-only guard.

FAILS OPEN, VISIBLY (on Stop). No transcript, no usage line, a bad argument, an unusable
session_id, a marker that cannot be written, or any exception: a `systemMessage` saying so
and "Not blocking", exit 0. Always exit 0 -- an exit 2 from a Stop hook blocks the turn, and
a crash must never do that.

LOCAL: THE PLUGIN. The master copy and its self-test live in dev-process; the hook ships in
the `dev-process` plugin (plugin/hooks/hooks.json registers it under `Stop` and, since SQ8,
under `PostToolUse` for every tool), so a merge with a plugin version bump is the release.
Record: docs/doctrine/claude-config-under-git.md.

CLOUD: CARRIED. The plugin does not load in a cloud session (CC11b), so since CC11c this file
is also registered verbatim in .claude/distribution.json (target `.claude/hooks/`), and the
carried stop_gate.py runs it when `CLAUDE_CODE_REMOTE` is `true`, on Stop, with `--threshold`
only -- the other two arguments keep their defaults. It is not registered in any adopter's
settings.json, and there is no PostToolUse in cloud. Record: docs/doctrine/cloud-sessions.md.

    python context_size_warning.py --threshold 300000 [--warn 200000] [--every 50000] < payload.json
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from typing import NamedTuple

DEFAULT_THRESHOLD = 300_000
DEFAULT_EVERY = 50_000

# Module constants rather than literals so the self-test can point them at temp values.
MARKER_DIRECTORY = os.path.join(tempfile.gettempdir(), "claude-context-warning")
# Cut from 4 MB by SQ8: this runs after every tool call. The chunk doubles when needed.
TAIL_CHUNK_BYTES = 256 * 1024

SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
TOKEN_COUNT_PATTERN = re.compile(r"[0-9]+")
USAGE_FIELDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
OPTIONS = ("--threshold", "--warn", "--every")
HANDLED_EVENTS = ("Stop", "PostToolUse")


class HookInputError(Exception):
    """An input this hook cannot work with. The message is shown to Pete as-is."""


class Limits(NamedTuple):
    """The three levels, in tokens: warn <= threshold; marks repeat every `every` after it."""

    threshold: int
    warn: int
    every: int


def did_not_run(why: str) -> dict:
    return {"systemMessage": f"Context-size warning did not run: {why}. Not blocking."}


def thousands(tokens: int) -> str:
    """312345 -> '312k'; 1500 -> '1.5k'. Whole thousands at the sizes this hook talks about."""
    if tokens >= 10_000 or tokens % 1000 == 0:
        return f"{tokens // 1000:,}k"
    return f"{tokens / 1000:.1f}k"


def parse_arguments(argv: list[str]) -> Limits:
    """Read `--threshold`, `--warn` and `--every`, each `<tokens>`, each at most once.

    Absent means the default: 300k, two thirds of the threshold, 50k. Hand-rolled rather
    than argparse: argparse exits 2 on a bad argument, and an exit 2 from a Stop hook blocks
    the turn.
    """
    if len(argv) % 2:
        raise HookInputError(
            "expected pairs of '--threshold|--warn|--every <tokens>', got " + " ".join(argv)
        )
    given: dict[str, int] = {}
    for index in range(0, len(argv), 2):  # not zip(strict=): hooks run on older Pythons too
        option, raw = argv[index], argv[index + 1]
        if option not in OPTIONS:
            raise HookInputError(f"unknown option {option!r}; expected one of {', '.join(OPTIONS)}")
        if option in given:
            raise HookInputError(f"{option} given twice")
        if not TOKEN_COUNT_PATTERN.fullmatch(raw) or int(raw) <= 0:
            raise HookInputError(f"{option} must be a positive whole number, got {raw!r}")
        given[option] = int(raw)
    threshold = given.get("--threshold", DEFAULT_THRESHOLD)
    warn = given.get("--warn", max(1, threshold * 2 // 3))
    if warn > threshold:
        raise HookInputError(f"--warn {warn} must not be above --threshold {threshold}")
    return Limits(threshold, warn, given.get("--every", DEFAULT_EVERY))


def context_size_of_line(raw: bytes) -> int | None:
    """The context size recorded on one transcript line, or None if it records none."""
    if b'"usage"' not in raw:
        return None
    try:
        entry = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None  # a malformed line, or the half-written last line of a live file
    if not isinstance(entry, dict) or entry.get("type") != "assistant":
        return None
    if entry.get("isSidechain") is True:
        return None
    message = entry.get("message")
    usage = message.get("usage") if isinstance(message, dict) else None
    if not isinstance(usage, dict):
        return None
    total = 0
    for field in USAGE_FIELDS:
        value = usage.get(field, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        total += value
    return total or None  # all-zero usage is a synthetic entry, not a real call


def last_context_size(transcript_path: str) -> int | None:
    """The context size of the transcript's last main-thread call, or None if it has none.

    Reads backwards from the end in chunks that double in size. The first line of a chunk
    that does not start at byte 0 may be cut, so it is dropped; if it held the answer, the
    next, larger chunk holds it whole.
    """
    file_size = os.path.getsize(transcript_path)
    chunk = TAIL_CHUNK_BYTES
    with open(transcript_path, "rb") as handle:
        while True:
            start = max(0, file_size - chunk)
            handle.seek(start)
            lines = handle.read(file_size - start).split(b"\n")
            if start > 0:
                lines = lines[1:]
            for raw in reversed(lines):
                size = context_size_of_line(raw)
                if size is not None:
                    return size
            if start == 0:
                return None
            chunk *= 2


def marker_path(session_id: str, mark: int) -> str:
    return os.path.join(MARKER_DIRECTORY, f"{session_id}.{mark}.marker")


def claim_marker(session_id: str, mark: int) -> str:
    """Atomically record this crossing. Returns 'claimed', 'exists', or an error message."""
    path = marker_path(session_id, mark)
    try:
        os.makedirs(MARKER_DIRECTORY, exist_ok=True)
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        if os.path.isfile(path):
            return "exists"
        return f"{path} exists but is not a file"
    except OSError as exc:
        return f"{exc.strerror or exc!r} ({exc.filename or MARKER_DIRECTORY})"
    os.close(descriptor)
    return "claimed"


def release_markers_above(session_id: str, size: int) -> str | None:
    """Delete this session's markers for marks above `size`, so the next crossing speaks.

    Returns an error or None. Another session's markers, and a legacy `<session>.marker`
    from before SQ8, are never matched.
    """
    own = re.compile(rf"{re.escape(session_id)}\.([0-9]+)\.marker")
    try:
        names = os.listdir(MARKER_DIRECTORY)
    except (FileNotFoundError, NotADirectoryError):
        return None  # no marker directory yet: nothing to release
    except OSError as exc:
        return f"{exc.strerror or exc!r} ({exc.filename or MARKER_DIRECTORY})"
    for name in names:
        match = own.fullmatch(name)
        if match is None or int(match.group(1)) <= size:
            continue
        try:
            os.remove(os.path.join(MARKER_DIRECTORY, name))
        except FileNotFoundError:
            continue  # another event of the same session got there first
        except OSError as exc:
            return f"{exc.strerror or exc!r} ({exc.filename or name})"
    return None


def hand_off_mark(size: int, limits: Limits) -> int:
    """The highest hand-off mark at or below `size`: the threshold, then every `every` after."""
    return limits.threshold + (size - limits.threshold) // limits.every * limits.every


def warn_context(size: int, limits: Limits) -> str:
    n, w, t = thousands(size), thousands(limits.warn), thousands(limits.threshold)
    return (
        f"Context check: this session is at {n} tokens, past the {w} mark. Every tool call "
        f"re-reads all of it, and a session hands off at {t}. Estimate what is left of the "
        f"unit. If it will not fit before {t}, plan to hand off at the end of the step you "
        "are on, as a same-unit continuation: commit and push, add a Progress section to the "
        "unit's plan, then wrap-session with the continuation baton. Do not start a long new "
        "step. This is said once."
    )


def block_reason(size: int, mark: int, limits: Limits) -> str:
    n, m, e = thousands(size), thousands(mark), thousands(limits.every)
    return (
        f"This session's context is {n} tokens, past the {m} mark, and every further tool "
        "call re-reads all of it. Finish the step you are on; do not start a new one. Commit "
        "and push the work so far (a work-in-progress commit says what is unfinished). Add a "
        "`## Progress (session N, date)` section to the unit's plan: what is done, what is in "
        "flight, the next real step, what was learnt; commit and push. Then run "
        "`git switch --detach` and run wrap-session with a same-unit continuation baton "
        "(`Unit: <ID>`, then `Continue <ID> from <plan path>, section \"Progress\". Branch "
        "<b>, PR #n (or none yet).`); `go` starts it. If only the merge is left, offer the "
        "merge go instead. Do not open the pull request just to hand off. This blocks once "
        f"per mark; it speaks again at every further {e}, and again if the context drops "
        f"below {m} and crosses it again."
    )


def note_to_pete(size: int, mark: int) -> str:
    return f"Context {thousands(size)}, past {thousands(mark)}: hand off to a fresh session."


def warn_note_to_pete(size: int, limits: Limits) -> str:
    return f"Context {thousands(size)}, past {thousands(limits.warn)}: plan the hand-off."


def level_document(event: str, session_id: str, size: int, limits: Limits) -> dict | None:
    """What this event says at this size, claiming the level's marker. None is silence.

    PostToolUse speaks only when it claims; Stop also shows Pete a note for a level that is
    already claimed, and says so when a marker cannot be written.
    """
    if size < limits.warn:
        return None

    if size < limits.threshold:
        if event != "Stop":
            claim = claim_marker(session_id, limits.warn)
            if claim != "claimed":
                return None  # claimed already, or unwritable: the next Stop says which
            return {
                "hookSpecificOutput": {
                    "hookEventName": event,
                    "additionalContext": warn_context(size, limits),
                },
                "systemMessage": warn_note_to_pete(size, limits),
            }
        return {"systemMessage": warn_note_to_pete(size, limits)}  # Stop claims nothing

    mark = hand_off_mark(size, limits)
    claim = claim_marker(session_id, mark)
    if claim == "claimed":
        return {
            "decision": "block",
            "reason": block_reason(size, mark, limits),
            "systemMessage": note_to_pete(size, mark),
        }
    if event != "Stop":
        return None
    if claim == "exists":
        return {"systemMessage": note_to_pete(size, mark)}
    return {
        "systemMessage": (
            f"{note_to_pete(size, mark)} (Could not record the warning: {claim}. "
            "Not blocking.)"
        )
    }


def evaluate(payload: object, limits: Limits) -> dict | None:
    """Return the JSON document to print, or None to stay silent.

    Kept separate from main() so the self-test can drive the decision path without a
    subprocess, and so main() has nothing in it but I/O.
    """
    if not isinstance(payload, dict):
        return did_not_run("the hook input was not a JSON object")
    event = payload.get("hook_event_name")
    if event not in HANDLED_EVENTS:
        return None
    if event == "PostToolUse" and payload.get("agent_id"):
        return None  # a subagent's tool call: not this session's context to act on

    def failure(why: str) -> dict | None:
        """A reason this hook cannot run. PostToolUse stays silent; the next Stop says it."""
        return did_not_run(why) if event == "Stop" else None

    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not SESSION_ID_PATTERN.match(session_id):
        return failure(f"session_id {session_id!r} is not usable as a file name")

    transcript_path = payload.get("transcript_path")
    if not isinstance(transcript_path, str) or not transcript_path:
        return failure("the hook input has no transcript_path")
    try:
        size = last_context_size(transcript_path)
    except OSError as exc:
        return failure(f"could not read the transcript ({exc.strerror or exc!r})")
    if size is None:
        return failure("the transcript records no context size yet")

    problem = release_markers_above(session_id, size)
    document = level_document(event, session_id, size, limits)
    if document is None and problem and event == "Stop":
        return {
            "systemMessage": (
                f"Context-size warning could not re-arm: {problem}. The next crossing of "
                f"{thousands(limits.warn)} will show a note but not block."
            )
        }
    return document


def failed_run(payload: object, why: str) -> dict | None:
    """A visible note, except on PostToolUse, which stays silent (the next Stop says it)."""
    quiet = isinstance(payload, dict) and payload.get("hook_event_name") == "PostToolUse"
    return None if quiet else did_not_run(why)


def run(argv: list[str], stdin_text: str) -> dict | None:
    """The whole hook, inputs to output, with every failure turned into a visible note."""
    payload: object = None
    try:
        try:
            payload = json.loads(stdin_text)
        except ValueError:
            return did_not_run("the hook input was not JSON")
        return evaluate(payload, parse_arguments(argv))
    except HookInputError as exc:
        return failed_run(payload, str(exc))
    except Exception as exc:  # noqa: BLE001 -- fail open on anything, but say so
        return failed_run(payload, f"unexpected error {exc!r}")


def main() -> None:
    document = run(sys.argv[1:], sys.stdin.read())
    if document is not None:
        print(json.dumps(document))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        # Last resort: run() already turns every reachable failure into a note, so this is
        # stdin or stdout itself failing. Exiting 0 is the one thing that must still happen.
        pass
    sys.exit(0)
