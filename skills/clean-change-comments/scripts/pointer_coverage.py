#!/usr/bin/env python3
"""Report which statements in the pointer resolver never run under a fixture.

The resolver has half a dozen functions with many small branches, and a
regression fixture built from "shapes I already know" keeps missing the
ones nobody thought of. A branch that never executes is where the next
silent bug lives: a crash, a wrong label, an exemption that swallows a
real pointer. This tool answers "what did the fixture NOT reach" so the
next sample has a target instead of a guess.

Usage:
    pointer_coverage.py <fixture-root> [<fixture-root> ...]
                        [--repo-root DIR]... [--external-map NAME=DIR]...
                        [--threshold N] [--json]

Several fixture roots are traced in one process so their coverage
accumulates; --repo-root / --external-map apply to every root (a root
that is not a git repo simply ignores them).

It imports detect_change_narrative from the same directory, runs the
dangling-pointer pass over every .md file under <fixture-root> with the
same --repo-root / --external-map configuration a real scan would use,
and prints, per hot function, the statement lines that were never
executed. Without that configuration the resolver's cross-repo branches
never fire and show up as false gaps.
Docstring, ``def`` and comment lines are not statements and are skipped.

Exit status is 0 unless --threshold is given and the number of
never-executed statements exceeds it.

Reading the number: a non-zero count is not by itself a defect. On the
reference fixture the resolver settles at 16 never-executed statements,
all classified: defensive guards the extraction regex cannot reach
(empty target, dot/star basename, http-prefix URL, destination regex
miss), double guards on anchor residue, the cache-miss path whose hit
path is covered, git/IO failure handlers that need a mock, and the two
shapes the extractor does not produce yet (bare alias ``R5``, bare
section ``§3``). Raise the threshold only after classifying what moved;
a jump from 16 means a branch lost its sample, not that the code got
worse.

Environment-neutral: the fixture is whatever directory the caller passes;
nothing here names a repo, a host or a project.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import detect_change_narrative as m  # noqa: E402

HOT = (
    "_resolve_pointer",
    "_destination_unreachable",
    "_dangling_targets",
    "_classify_unresolved",
    "_has_deletion_record",
    "_anchor_in_file",
    "_alias_in_headings",
)


def _function_span(src, name):
    """Return (start_line, end_line) 1-based for *name*, or None."""
    start = None
    for i, line in enumerate(src, 1):
        if line.startswith("def " + name + "("):
            start = i
            break
    if start is None:
        return None
    for j in range(start + 1, len(src) + 1):
        if src[j - 1].startswith("def ") or src[j - 1].startswith("class "):
            return start, j - 1
    return start, len(src)


def _statement_lines(src, start, end):
    """Line numbers in [start, end] that are real statements.

    Skips the def line, blank lines, comment-only lines, and the body of
    the docstring (delimited by triple quotes, which in this module only
    ever appear as a docstring).
    """
    out = []
    in_doc = False
    for i in range(start, end + 1):
        s = src[i - 1].strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith('"""') or s.startswith("'''"):
            q = s[:3]
            if s.count(q) >= 2 and len(s) > 3:
                continue  # one-line docstring
            in_doc = not in_doc
            continue
        if in_doc:
            continue
        if i == start:
            continue
        out.append(i)
    return out


def _run_fixture(root, repo_roots, external_map):
    """Run the dangling pass over every .md under *root* (recursively)."""
    m.EXTRA_REPO_ROOTS[:] = list(repo_roots)
    m.EXTERNAL_MAP.clear()
    m.EXTERNAL_MAP.update(external_map)
    for dp, dn, fns in os.walk(root):
        dn[:] = [d for d in dn if d not in (".git", "__pycache__")]
        for fn in fns:
            if not fn.lower().endswith(".md"):
                continue
            p = os.path.join(dp, fn)
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.read().splitlines()
            except OSError:
                continue
            m._dangling_hits(p, list(enumerate(lines, 1)))


def measure(fixture_roots, repo_roots=(), external_map=None):
    """Return {function: {"statements": n, "missed": [lines], "total": n}}."""
    src = open(m.__file__, encoding="utf-8").read().splitlines()
    executed = {fn: set() for fn in HOT}

    def tracer(frame, event, arg):
        if event != "call":
            return None
        fn = frame.f_code.co_name
        if fn not in executed:
            return None

        def local(fr, ev, ar):
            if ev == "line":
                executed[fn].add(fr.f_lineno)
            return local

        return local

    sys.settrace(tracer)
    try:
        for root in fixture_roots:
            # A root that is not a git repo has no history to ask and no
            # sibling to borrow; --repo-root would give it a resolution base
            # it must not have, so the no-repo branches stay reachable.
            is_repo = os.path.isdir(os.path.join(root, ".git"))
            _run_fixture(root, repo_roots if is_repo else [], external_map or {})
    finally:
        sys.settrace(None)

    result = {}
    for fn in HOT:
        span = _function_span(src, fn)
        if span is None:
            continue
        stmts = _statement_lines(src, *span)
        missed = [ln for ln in stmts if ln not in executed[fn]]
        result[fn] = {
            "statements": len(stmts),
            "missed": missed,
            "total_missed": len(missed),
            "missed_source": {ln: src[ln - 1].strip() for ln in missed},
        }
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("fixture_roots", nargs="+", help="one or more directories holding .md fixture files")
    ap.add_argument("--threshold", type=int, default=None,
                    help="exit 1 if total never-executed statements exceed this")
    ap.add_argument("--repo-root", action="append", default=[],
                    help="sibling repo root, same semantics as the scanner's flag")
    ap.add_argument("--external-map", action="append", default=[],
                    metavar="NAME=DIR", help="same semantics as the scanner's flag")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    for r in args.fixture_roots:
        if not os.path.isdir(r):
            print(f"not a directory: {r}", file=sys.stderr)
            return 2

    ext = {}
    for item in args.external_map:
        name, sep, d = item.partition("=")
        if not sep or not d:
            print(f"bad --external-map {item!r}, expected NAME=DIR", file=sys.stderr)
            return 2
        ext[name] = d
    result = measure(args.fixture_roots, args.repo_root, ext)
    total = sum(r["total_missed"] for r in result.values())

    if args.json:
        print(json.dumps({"total_missed": total, "functions": result},
                         ensure_ascii=False, indent=2))
    else:
        for fn in HOT:
            if fn not in result:
                continue
            r = result[fn]
            pct = 100 * (r["statements"] - r["total_missed"]) // r["statements"] if r["statements"] else 100
            print(f"{fn}: {r['statements']} stmts, {r['total_missed']} never executed ({pct}% covered)")
            for ln in r["missed"]:
                print(f"    L{ln}: {r['missed_source'][ln][:100]}")
        print(f"\nTOTAL never-executed statements: {total}")

    if args.threshold is not None and total > args.threshold:
        print(f"FAIL: {total} > threshold {args.threshold}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
