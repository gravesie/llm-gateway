#!/usr/bin/env python3
"""Decide which tests a change needs: none, one area's, or the full suite.

The original question (FL10 + TE3) is "does this push touch nothing but the repo's declared
bookkeeping files?". ST4 widens it to one answer for the pre-push hook, CI and a session:
see "The test map" at the end of this docstring. A repo with no `.claude/test-scope.json`
gets exactly the original behaviour, described first.

Why this exists
---------------
The pre-push hook runs the full test suite on every push. A push that changes only files
no test reads (a loop's queue and to-do list, say) gains nothing from that and can cost
ten minutes. This script is the hook's one question: is every path in the pushed range a
declared bookkeeping path? CI still runs the full suite on the PR and on `main`, so a wrong
answer here costs a red PR, never a red `main`.

It fails closed. Exit 0 means "skip the tests" and is returned only when every case is
settled and every changed path is listed. Exit 1 means "run the tests", and so does any
other exit and any crash: the hook treats anything but 0 as "run them".

Usage (the hook does this; git supplies the stdin)
-----
    python scripts/check_push_scope.py <remote name> [<remote url>] < pre-push stdin

stdin is git's pre-push feed, one line per ref:
    <local ref> <local sha> <remote ref> <remote sha>

The list: `.claude/bookkeeping.json`
-----------------------------------
    {"paths": [".claude/queue.json", "PETE-TODO.md"]}

An entry is an exact repo-relative path, `dir/**` (everything under `dir/`), or
`dir/*.ext` (the files directly in `dir/` ending `.ext`, never nested; `dir` is required, so
a bare `*.md` is invalid). Nothing else: any other wildcard, an absolute path, `..`, a
backslash or an empty entry makes the whole file invalid, and an invalid file is "run the
tests". A repo with no list never skips.

An optional `"except"` list names exact paths that never count as bookkeeping, even when an
entry matches them: `{"paths": ["docs/*.md"], "except": ["docs/roadmap.md"]}`. It takes
exact paths only (no wildcard, no `/**`), and an invalid one invalidates the file. Any key
other than `paths` and `except` does too.

What counts as "changed", per ref line
--------------------------------------
The question is whether the tree being pushed differs from the tree already on the remote
(which CI tested) in anything but bookkeeping, so this diffs trees, not commit file lists.
- delete (local sha all zeros): contributes nothing;
- existing remote ref whose sha is in the local object store: diff remote sha..local sha;
- new remote ref: diff from the merge-base with the remote's default branch
  (`refs/remotes/<remote>/HEAD`, else `<remote>/main`, else `<remote>/master`);
- remote sha not in the local store, or no base to diff from: undecidable, run the tests.
`--no-renames`, so a rename counts both its old and its new path.

The test map (ST4): `.claude/test-scope.json`
----------------------------------------------
    {
      "local": "targeted",
      "full_command": "python -m pytest",
      "records": [".claude/queue.json", "PETE-TODO.md", "docs/*.md"],
      "except": ["docs/llm-features.md"],
      "areas": [
        {"name": "front end", "paths": ["app/static/**", "app/templates/**"],
         "tests": ["tests/frontend"]}
      ]
    }
- `records` and `except`: the bookkeeping grammar above, unchanged. With no map, a
  `.claude/bookkeeping.json` is read as `records` and `except`.
- `areas`: each has a non-empty `name`, `paths` (the same grammar) and `tests` (exact
  repo-relative files or directories, no wildcard, no whitespace, none starting with `-`;
  at least one). An area with no tests is invalid.
- `local`: `"full"` (the default) or `"targeted"`. The hook reads it with `--local`.
- `full_command`: a non-empty string. Nothing here runs it; the session guard reads it.
- Any other key anywhere, or any entry outside the grammar, makes the whole map invalid.

One answer, three ways to name the change (prints one line on stdout, exit 0):

    check_push_scope.py --answer <remote> [<url>] < pre-push stdin   # the hook
    check_push_scope.py --answer --base <ref> --head <ref>           # CI
    check_push_scope.py --answer --working [--base <ref>]            # a session

    none               every changed path is a record
    targeted <paths>   every other changed path is in an area (or is a test file listed
                       under one); <paths> are those areas' tests plus each changed test
                       file, deduplicated, space-separated
    full               anything else

`--local` prints the map's `local` value. Both fail closed: a missing or invalid map, an
unknown base, a shallow clone, a mapped test path that does not exist (a deleted test file
included), a changed `.claude/test-scope.json`, or any crash prints `full` (`local` prints
`full`). The reason goes to stderr. `--working` is the diff against the merge-base with
`--base` (default: the default branch of `origin`), plus uncommitted and untracked files.

Without `--answer` or `--local` the script keeps its original contract (exit 0 = skip the
tests, anything else = run them); with a map present, exit 0 means the answer is `none`.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

LIST_RELATIVE_PATH = Path(".claude") / "bookkeeping.json"
SCOPE_RELATIVE_PATH = Path(".claude") / "test-scope.json"

SKIP = 0
RUN_TESTS = 1
FAILED = 2  # the check itself broke; the hook treats it exactly like RUN_TESTS

# How many paths the skip message names before it says "+N more".
MAX_NAMED = 8

_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_DRIVE = re.compile(r"^[A-Za-z]:")
_WILDCARDS = "*?[]"
# The one wildcard segment allowed besides a trailing `/**`: a star and a plain extension.
_FLAT_NAME = re.compile(r"^\*\.[A-Za-z0-9]{1,10}$")
_LIST_KEYS = {"paths", "except"}
_SCOPE_KEYS = {"local", "full_command", "records", "except", "areas"}
_AREA_KEYS = {"name", "paths", "tests"}
LOCAL_MODES = ("full", "targeted")

# The three answers. `full` is also every failure.
ANSWER_NONE = "none"
ANSWER_TARGETED = "targeted"
ANSWER_FULL = "full"


class ConfigError(Exception):
    """`.claude/bookkeeping.json` is present and unusable."""


class Undecidable(Exception):
    """The pushed range cannot be settled here, so the tests must run."""


@dataclass(frozen=True)
class Entry:
    """One list entry: an exact `path`; when `is_dir`, everything under it; when `ext` is
    set (`.md`), the files directly in directory `path` that end with it."""

    path: str
    is_dir: bool
    ext: str | None = None

    def matches(self, changed: str) -> bool:
        if self.ext is not None:
            parent, _, name = changed.rpartition("/")
            return parent == self.path and name.endswith(self.ext) and len(name) > len(self.ext)
        if self.is_dir:
            return changed.startswith(self.path + "/")
        return changed == self.path

    def __str__(self) -> str:
        if self.ext is not None:
            return f"{self.path}/*{self.ext}"
        return f"{self.path}/**" if self.is_dir else self.path


class EntryList(list):
    """The list's entries, plus the exact paths its `except` list takes back out."""

    excepted: frozenset[str] = frozenset()


# ---- the list ------------------------------------------------------------------------


def parse_entry(raw: object) -> Entry:
    """One list entry, or ConfigError saying why it is not in the grammar."""
    if not isinstance(raw, str):
        raise ConfigError(f"entry {raw!r} is not a string")
    if not raw or raw != raw.strip():
        raise ConfigError(f"entry {raw!r} is empty or has leading or trailing whitespace")
    if "\\" in raw or any(ord(ch) < 32 for ch in raw):
        raise ConfigError(f"entry {raw!r} has a backslash or a control character")
    if raw.startswith("/") or _DRIVE.match(raw):
        raise ConfigError(f"entry {raw!r} is absolute; paths are repo-relative")

    is_dir = raw.endswith("/**")
    path = raw[: -len("/**")] if is_dir else raw
    ext = None
    parent, _, last = raw.rpartition("/")
    if not is_dir and parent and _FLAT_NAME.match(last):
        path, ext = parent, last[1:]
    if not path:
        raise ConfigError(f"entry {raw!r} names no directory")
    for segment in path.split("/"):
        if segment in ("", ".", ".."):
            raise ConfigError(f"entry {raw!r} has an empty, '.' or '..' path segment")
        if any(ch in segment for ch in _WILDCARDS):
            raise ConfigError(
                f"entry {raw!r} has a wildcard; only a trailing '/**' or a final '*.ext' is allowed"
            )
    return Entry(path=path, is_dir=is_dir, ext=ext)


def parse_exact(raw: object, what: str) -> str:
    """One exact path (`what` names the field in the error), nothing wider."""
    entry = parse_entry(raw)
    if entry.is_dir or entry.ext is not None:
        raise ConfigError(f"{what} {raw!r} must be an exact path, not a wildcard")
    return entry.path


def parse_except(raw: object) -> str:
    """One `except` path: an exact entry, nothing wider."""
    return parse_exact(raw, "except entry")


def parse_list(text: str) -> EntryList:
    """The entries in the text of a bookkeeping file, or ConfigError."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise ConfigError(f"not valid JSON: {error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("paths"), list):
        raise ConfigError('expected an object with a "paths" list')
    unknown = sorted(set(data) - _LIST_KEYS)
    if unknown:
        raise ConfigError(f"unknown key {unknown[0]!r}; only 'paths' and 'except' are allowed")
    excepted = data.get("except", [])
    if not isinstance(excepted, list):
        raise ConfigError('"except" must be a list of exact paths')
    entries = EntryList(parse_entry(raw) for raw in data["paths"])
    entries.excepted = frozenset(parse_except(raw) for raw in excepted)
    return entries


def load_list(root: Path) -> EntryList | None:
    """The repo's entries, or None when it has no list (no skipping, ever)."""
    path = root / LIST_RELATIVE_PATH
    if not path.is_file():
        return None
    try:
        return parse_list(path.read_text(encoding="utf-8"))
    except ConfigError as error:
        raise ConfigError(f"{LIST_RELATIVE_PATH.as_posix()}: {error}") from error


def is_bookkeeping(changed: str, entries: EntryList) -> bool:
    if changed in entries.excepted:
        return False
    return any(entry.matches(changed) for entry in entries)


# ---- the test map (ST4) --------------------------------------------------------------


@dataclass(frozen=True)
class Area:
    """A named group of source paths and the tests that cover them."""

    name: str
    entries: tuple[Entry, ...]
    tests: tuple[str, ...]


@dataclass(frozen=True)
class Scope:
    """The parsed map. `full_command` is carried for the session guard; this script never
    runs it."""

    local: str
    full_command: str | None
    records: EntryList
    areas: tuple[Area, ...]


@dataclass(frozen=True)
class Verdict:
    """One answer, and why. Only `line()` goes on stdout."""

    kind: str
    tests: tuple[str, ...] = ()
    reason: str = ""

    def line(self) -> str:
        if self.kind == ANSWER_TARGETED:
            return f"{ANSWER_TARGETED} {' '.join(self.tests)}"
        return self.kind


def full_verdict(reason: str) -> Verdict:
    return Verdict(ANSWER_FULL, reason=reason)


def build_entry_list(paths: object, excepted: object) -> EntryList:
    """Entries from a `paths`-style list and its `except` list, or ConfigError."""
    if not isinstance(paths, list):
        raise ConfigError("expected a list of paths")
    if not isinstance(excepted, list):
        raise ConfigError('"except" must be a list of exact paths')
    entries = EntryList(parse_entry(raw) for raw in paths)
    entries.excepted = frozenset(parse_except(raw) for raw in excepted)
    return entries


def parse_test_path(raw: object) -> str:
    """One area test: an exact file or directory the answer line can carry safely."""
    path = parse_exact(raw, "tests entry")
    if any(ch.isspace() for ch in path) or path.startswith("-"):
        raise ConfigError(f"tests entry {raw!r} has whitespace or starts with '-'")
    return path


def parse_area(raw: object) -> Area:
    if not isinstance(raw, dict):
        raise ConfigError(f"area {raw!r} is not an object")
    unknown = sorted(set(raw) - _AREA_KEYS)
    if unknown:
        raise ConfigError(f"unknown area key {unknown[0]!r}; only name, paths and tests")
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ConfigError('every area needs a non-empty "name"')
    for key in ("paths", "tests"):
        if not isinstance(raw.get(key), list) or not raw[key]:
            raise ConfigError(f'area {name!r} needs a non-empty "{key}" list')
    return Area(
        name=name,
        entries=tuple(parse_entry(item) for item in raw["paths"]),
        tests=tuple(parse_test_path(item) for item in raw["tests"]),
    )


def parse_scope(text: str) -> Scope:
    """The map in the text of a test-scope file, or ConfigError."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise ConfigError(f"not valid JSON: {error}") from error
    if not isinstance(data, dict):
        raise ConfigError("expected a JSON object")
    unknown = sorted(set(data) - _SCOPE_KEYS)
    if unknown:
        raise ConfigError(f"unknown key {unknown[0]!r}; allowed: {', '.join(sorted(_SCOPE_KEYS))}")
    local = data.get("local", "full")
    if local not in LOCAL_MODES:
        raise ConfigError('"local" must be "full" or "targeted"')
    full_command = data.get("full_command")
    if full_command is not None and (
        not isinstance(full_command, str)
        or not full_command.strip()
        or any(ord(ch) < 32 for ch in full_command)
    ):
        raise ConfigError('"full_command" must be a non-empty one-line string')
    areas = data.get("areas", [])
    if not isinstance(areas, list):
        raise ConfigError('"areas" must be a list')
    return Scope(
        local=local,
        full_command=full_command,
        records=build_entry_list(data.get("records", []), data.get("except", [])),
        areas=tuple(parse_area(raw) for raw in areas),
    )


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"cannot read it: {error}") from error


def load_scope(root: Path) -> Scope | None:
    """The repo's map; failing that, its bookkeeping list read as `records`; else None."""
    scope_path = root / SCOPE_RELATIVE_PATH
    if scope_path.is_file():
        try:
            return parse_scope(read_text(scope_path))
        except ConfigError as error:
            raise ConfigError(f"{SCOPE_RELATIVE_PATH.as_posix()}: {error}") from error
    records = load_list(root)
    if records is None:
        return None
    return Scope(local="full", full_command=None, records=records, areas=())


def own_tests_for(path: str, area: Area) -> bool:
    """True when `path` is, or sits under, one of the area's test entries."""
    return any(path == test or path.startswith(test + "/") for test in area.tests)


def tests_for_path(path: str, scope: Scope) -> set[str] | None:
    """The tests one non-record path calls for; None when no area claims it. A changed test
    file counts as its own test."""
    found: set[str] = set()
    for area in scope.areas:
        if any(entry.matches(path) for entry in area.entries):
            found.update(area.tests)
        if own_tests_for(path, area):
            found.add(path)
    return found or None


def drop_covered(names: set[str]) -> list[str]:
    """Sorted names, minus any file or directory inside another name in the set."""
    ordered = sorted(names)
    return [
        name
        for name in ordered
        if not any(other != name and name.startswith(other + "/") for other in ordered)
    ]


def classify(root: Path, scope: Scope, changed: set[str]) -> Verdict:
    """The answer for a set of changed paths. Never raises for a bad change set: it says full."""
    if not changed:
        return Verdict(ANSWER_NONE, reason="no files change")
    if SCOPE_RELATIVE_PATH.as_posix() in changed:
        return full_verdict(f"{SCOPE_RELATIVE_PATH.as_posix()} itself changed")
    others = sorted(path for path in changed if not is_bookkeeping(path, scope.records))
    if not others:
        return Verdict(ANSWER_NONE, reason=f"records only: {describe(sorted(changed))}")

    tests: set[str] = set()
    unmapped: list[str] = []
    for path in others:
        found = tests_for_path(path, scope)
        if found is None:
            unmapped.append(path)
        else:
            tests |= found
    if unmapped:
        return full_verdict(f"not in any area: {describe(unmapped)}")

    names = drop_covered(tests)
    unsafe = [n for n in names if any(ch.isspace() for ch in n) or n.startswith("-")]
    if unsafe:
        return full_verdict(f"a test path cannot be named safely: {describe(unsafe)}")
    missing = [n for n in names if not (root / n).exists()]
    if missing:
        return full_verdict(f"a mapped test path does not exist: {describe(missing)}")
    return Verdict(ANSWER_TARGETED, tuple(names), reason=f"areas cover {describe(others)}")


# ---- the pushed range ----------------------------------------------------------------


def run_git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise Undecidable(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def has_commit(root: Path, sha: str) -> bool:
    probe = subprocess.run(
        ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
        cwd=root,
        capture_output=True,
    )
    return probe.returncode == 0


def resolve_base(root: Path, remote: str) -> str:
    """The remote's default branch tip, as far as this clone knows it."""
    for ref in (
        f"refs/remotes/{remote}/HEAD",
        f"refs/remotes/{remote}/main",
        f"refs/remotes/{remote}/master",
    ):
        probe = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        if probe.returncode == 0 and probe.stdout.strip():
            return probe.stdout.strip()
    raise Undecidable(f"no default branch for remote {remote!r} to diff a new ref against")


def diff_paths(root: Path, older: str, newer: str) -> set[str]:
    out = run_git(root, "diff", "--name-only", "--no-renames", "-z", older, newer)
    return {path for path in out.split("\0") if path}


def paths_for_line(root: Path, remote: str, line: str) -> set[str]:
    """Paths one ref line puts on the remote, or Undecidable."""
    fields = line.split()
    if len(fields) != 4:
        raise Undecidable(f"unreadable ref line: {line!r}")
    _local_ref, local_sha, _remote_ref, remote_sha = fields
    for sha in (local_sha, remote_sha):
        if not _SHA.match(sha):
            raise Undecidable(f"not a commit id: {sha!r}")

    if set(local_sha) == {"0"}:
        return set()  # a delete puts no code anywhere
    if not has_commit(root, local_sha):
        raise Undecidable(f"pushed commit {local_sha[:12]} is not in this clone")
    if set(remote_sha) == {"0"}:
        base = run_git(root, "merge-base", local_sha, resolve_base(root, remote)).strip()
        return diff_paths(root, base, local_sha)
    if not has_commit(root, remote_sha):
        raise Undecidable(f"the remote's commit {remote_sha[:12]} is not in this clone")
    return diff_paths(root, remote_sha, local_sha)


def changed_paths(root: Path, remote: str, stdin_text: str) -> set[str] | None:
    """Union of paths over every ref line; None when there was no line to judge."""
    lines = [line for line in stdin_text.splitlines() if line.strip()]
    if not lines:
        return None
    changed: set[str] = set()
    for line in lines:
        changed |= paths_for_line(root, remote, line)
    return changed


def resolve_commit(root: Path, ref: str) -> str:
    """The commit id a `--base` or `--head` names, or Undecidable (unknown, or not here)."""
    if not ref or ref.startswith("-") or any(ch.isspace() for ch in ref):
        raise Undecidable(f"not a usable ref: {ref!r}")
    return run_git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()


def paths_between(root: Path, base: str, head: str) -> set[str]:
    """CI: the tree difference between two commits. An unknown or missing commit (a shallow
    clone that never fetched the base) is Undecidable."""
    return diff_paths(root, resolve_commit(root, base), resolve_commit(root, head))


def split_z(output: str) -> set[str]:
    return {path for path in output.split("\0") if path}


def paths_in_working_tree(root: Path, base: str | None) -> set[str]:
    """A session: what differs from the merge-base with `base` (default: origin's default
    branch), committed or not, plus untracked files."""
    base_sha = resolve_commit(root, base) if base else resolve_base(root, "origin")
    fork = run_git(root, "merge-base", base_sha, "HEAD").strip()
    tracked = run_git(root, "diff", "--name-only", "--no-renames", "-z", fork)
    untracked = run_git(root, "ls-files", "--others", "--exclude-standard", "-z")
    return split_z(tracked) | split_z(untracked)


# ---- decision ------------------------------------------------------------------------


def describe(paths: list[str]) -> str:
    named = ", ".join(paths[:MAX_NAMED])
    extra = len(paths) - MAX_NAMED
    return f"{named}, +{extra} more" if extra > 0 else named


def decide(root: Path, remote: str, stdin_text: str) -> tuple[int, str]:
    """(exit code, message). The message goes to stdout on SKIP, stderr otherwise."""
    if (root / SCOPE_RELATIVE_PATH).is_file():
        return decide_with_scope(root, remote, stdin_text)
    entries = load_list(root)
    if entries is None:
        return RUN_TESTS, f"no {LIST_RELATIVE_PATH.as_posix()}, so every push runs the tests"
    try:
        changed = changed_paths(root, remote, stdin_text)
    except Undecidable as reason:
        return RUN_TESTS, f"cannot settle the pushed range ({reason}); running the tests"
    if changed is None:
        return RUN_TESTS, "no push on stdin to judge; running the tests"
    if not changed:
        return SKIP, "no files change on the remote"
    others = sorted(path for path in changed if not is_bookkeeping(path, entries))
    if others:
        return RUN_TESTS, f"not bookkeeping: {describe(others)}"
    return SKIP, describe(sorted(changed))


def decide_with_scope(root: Path, remote: str, stdin_text: str) -> tuple[int, str]:
    """The original exit-code contract for a repo that has a test map: SKIP only on `none`."""
    scope = load_scope(root)
    if scope is None:  # the file vanished between the check and the read
        return RUN_TESTS, f"no {SCOPE_RELATIVE_PATH.as_posix()}; running the tests"
    try:
        changed = changed_paths(root, remote, stdin_text)
    except Undecidable as reason:
        return RUN_TESTS, f"cannot settle the pushed range ({reason}); running the tests"
    if changed is None:
        return RUN_TESTS, "no push on stdin to judge; running the tests"
    verdict = classify(root, scope, changed)
    return (SKIP if verdict.kind == ANSWER_NONE else RUN_TESTS), verdict.reason


# ---- the answer (ST4) ----------------------------------------------------------------


def parse_answer_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="check_push_scope.py",
        description="Print which tests a change needs: none, targeted <paths>, or full.",
    )
    parser.add_argument("--answer", action="store_true", help="print the answer line")
    parser.add_argument("--local", action="store_true", help="print the map's local mode")
    parser.add_argument("--base", help="CI and --working: the commit to compare against")
    parser.add_argument("--head", help="CI: the commit under test (with --base)")
    parser.add_argument("--working", action="store_true", help="a session's own changes")
    parser.add_argument("remote", nargs="*", help="pre-push: <remote name> [<remote url>]")
    args = parser.parse_args(argv)
    if args.answer == args.local:
        parser.error("give exactly one of --answer and --local")
    if args.local:
        if args.base is not None or args.head is not None or args.working or args.remote:
            parser.error("--local takes no other argument")
        return args
    # `is not None`, not truthiness: an empty `--base ""` (a CI variable that did not expand)
    # is a ref that cannot be settled, so the answer is `full`, not a usage error.
    has_base, has_head = args.base is not None, args.head is not None
    sources = [bool(args.remote), args.working, (has_base or has_head) and not args.working]
    if sum(sources) != 1:
        parser.error("name the change one way: <remote>, --base with --head, or --working")
    if args.working and has_head:
        parser.error("--working takes no --head")
    if not args.working and not args.remote and not (has_base and has_head):
        parser.error("--base needs --head")
    if len(args.remote) > 2:
        parser.error("at most <remote name> and <remote url>")
    return args


def answer_for(root: Path, args: argparse.Namespace) -> Verdict:
    """The verdict for the change `args` names. Any failure to settle it is `full`."""
    try:
        scope = load_scope(root)
        if scope is None:
            return full_verdict(
                f"no {SCOPE_RELATIVE_PATH.as_posix()} or {LIST_RELATIVE_PATH.as_posix()}"
            )
        if args.working:
            changed: set[str] | None = paths_in_working_tree(root, args.base)
        elif args.remote:
            changed = changed_paths(root, args.remote[0], sys.stdin.read())
        else:
            changed = paths_between(root, args.base, args.head)
        if changed is None:
            return full_verdict("no push on stdin to judge")
        return classify(root, scope, changed)
    except ConfigError as error:
        return full_verdict(str(error))
    except Undecidable as reason:
        return full_verdict(f"cannot settle the change ({reason})")


def local_mode_for(root: Path) -> str:
    """The map's `local` value; `full` when there is no map or it cannot be read."""
    try:
        scope = load_scope(root)
    except ConfigError:
        return "full"
    return scope.local if scope is not None else "full"


def answer_main(argv: list[str]) -> int:
    """`--answer` and `--local`: stdout carries the answer alone, always exit 0. Only a usage
    error (argparse exits 2, nothing on stdout) says otherwise, and callers treat a missing
    or unreadable answer as `full`."""
    args = parse_answer_args(argv)
    try:
        root = find_root()
        if args.local:
            print(local_mode_for(root))
            return SKIP
        verdict = answer_for(root, args)
    except Exception as error:  # noqa: BLE001 - any crash must mean "full"
        print(f"check_push_scope: unexpected {type(error).__name__}: {error}", file=sys.stderr)
        verdict = full_verdict("the check crashed")
    print(f"check_push_scope: {verdict.kind}: {verdict.reason}", file=sys.stderr)
    print(verdict.line())
    return SKIP


def find_root() -> Path:
    out = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else Path.cwd()


def main(argv: list[str]) -> int:
    if any(arg in ("--answer", "--local") for arg in argv[1:]):
        return answer_main(argv[1:])
    if len(argv) < 2:
        print("usage: check_push_scope.py <remote name> [<remote url>] < stdin", file=sys.stderr)
        return FAILED
    try:
        code, message = decide(find_root(), argv[1], sys.stdin.read())
    except ConfigError as error:
        print(f"check_push_scope: {error}", file=sys.stderr)
        return FAILED
    except Exception as error:  # noqa: BLE001 - any crash must mean "run the tests"
        print(f"check_push_scope: unexpected {type(error).__name__}: {error}", file=sys.stderr)
        return FAILED
    print(message, file=sys.stdout if code == SKIP else sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
