#!/usr/bin/env python3
"""Build a throwaway two-repo fixture for the pointer resolver.

Writes a git repo under <dest>/repo plus a sibling repo under
<dest>/sibling, with the --repo-root pointing at the sibling. Every
pointer case is paired: one sample where the target exists, one where it
does not. A case that only has one truth exercises half its branch.

Usage:
    make_pointer_fixture.py <dest>     # dest must not exist

Environment-neutral: all paths are relative to <dest>; no repo, host or
project is named. Fixture file names avoid single letters and xxx/yyy
because the placeholder regex exempts those and the check never runs.
"""

import os
import subprocess
import sys


def w(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def git(root, *a):
    subprocess.run(["git", "-C", root, "-c", "user.email=f@x", "-c", "user.name=f", *a],
                   check=True, capture_output=True)


def build(dest):
    repo = os.path.join(dest, "repo")
    sib = os.path.join(dest, "sibling")
    os.makedirs(repo)
    os.makedirs(os.path.join(sib, "docs"))
    git(repo, "init", "-q")

    # --- live files the fixture points at -------------------------------
    w(repo, "shared/decisions.md", "# Decisions\n\n## ADR-0002\n\n## ADR-0007\n\nADR-0003 见下。ADR-0099 待定。\n")
    w(repo, "shared/adr/ADR-0007-auth.md", "# ADR-0007\n")
    w(repo, "live/guide.md", "# Live\n")
    w(repo, "other/guide.md", "# Other\n")
    w(repo, "shared/ui-12-console-completion-design.md", "# UI\n\n## 7. Checklist\n\n### R3\n")
    w(repo, "shared/ACCOUNT-PERMISSION-MODEL.md", "# Account\n\n## 14. Perms\n")
    w(repo, "shared/DESIGN-SPEC.md", "# Spec\n\n## 3. Real\n\n## 12. Decisions\n")
    w(repo, "docs/with-sections.md", "# Doc\n\n## 8.x P2\n\n## 12. Decisions\n")
    w(repo, "docs/multi.part.md", "# Multi\n\n## 1. Part\n")
    w(repo, "sub/invariants.md", "# Invariants\n\n## 1. First\n")
    w(repo, "deep/ACCOUNT-STORAGE-MODEL.md", "# Storage\n\n## 2. Layout\n")
    w(repo, "stale/dir/DRIFTED-FILE.md", "# Drifted\n")
    w(repo, "shared/dup-a/spec.md", "# A\n")
    w(repo, "shared/dup-b/spec.md", "# B\n")
    w(repo, "sub/doc.md", "# Doc\n\n见 invariants.md。\n见 invariants.md §1。\n")
    w(repo, "external/governance/miss-log.md", "# Miss log\n")
    w(sib, "docs/runner-auth.md", "# Runner auth\n")

    # --- files that WILL be deleted (history cases) ----------------------
    w(repo, "docs/old-name.md", "x\n")
    w(repo, "plans/old-plan.md", "x\n")
    w(repo, "plans/gone-2.md", "x\n")
    w(repo, "deep/runner-reflux-spec.md", "x\n")
    w(repo, "docs/runner-auth.md", "x\n")
    w(repo, "shared/runner-auth.md", "x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")

    # --- scan targets: every case in both truths ------------------------
    w(repo, "shared/c1-alive.md",
      "# C1\n"
      "见 docs/with-sections.md。\n"                       # relative path, exists
      "见 docs/with-sections.md §12。\n"                   # + existing section
      "见 docs/with-sections.md §99。\n"                   # + missing section -> [章节不存在]
      "见 `docs/with-sections.md` §12。\n"                 # backtick + space anchor
      "见 docs/with-sections.md§8.x。\n"                   # glued, placeholder-ish x
      "见 docs/vanished.md。\n"                            # path, missing, no claim -> dangling
      "见 docs/missing/thing.md。\n"                       # nested path, missing -> dangling
      "见 ACCOUNT-PERMISSION-MODEL §14。\n"                 # stem, exists, section exists
      "见 ACCOUNT-PERMISSION-MODEL §99。\n"                 # stem, exists, section missing
      "见 CONSOLE-UI-DESIGN §2。\n"                        # stem, missing -> dangling
      )
    w(repo, "shared/c2-alias.md",
      "# C2\n"
      "见 ADR-0007。\n"                                    # id with file -> OK
      "见 ADR-0002。\n"                                    # id only in heading -> [编号别名]
      "见 ADR-0099。\n"                                    # id nowhere -> dangling
      "## Decision ADR-0003\n"                             # defining heading -> skip
      "见 R3。\n"                                          # alias in a heading (ui-12 file has ### R3)
      "见 R5。\n"                                          # alias nowhere -> dangling
      )
    w(repo, "shared/c3-history.md",
      "# C3\n"
      "见 docs/old-name.md（已删除）。\n"                   # deleted, record -> [历史指针]
      "见 runner-reflux-spec.md（已删除）。\n"              # bare, deleted from deep/ -> record via glob
      "见 docs/never-tracked.md 已删除。\n"                # claimed deleted, no record -> [历史指针·未入库]
      "见 docs/runner-auth.md。\n"                        # deleted in repo, alive in sibling -> OK via --repo-root
      )
    w(repo, "shared/c4-moved.md",
      "# C4\n"
      "来源：原 docs/src-old.md，折叠入 docs/with-sections.md §12。\n"   # destination reachable -> [历史指针]
      "来源：原 docs/src-old.md，折叠入 docs/with-sections.md §99。\n"   # destination section missing -> [去向不可达]
      "路线图 docs/roadmap-old.md 已删，权威入 ui-12 R5。\n"          # ui-12 has no R5 -> [去向不可达]
      "路线图 docs/roadmap-old.md 已删，权威入 ui-12 R3。\n"          # ui-12 has ### R3 -> reachable
      "见 docs/with-sections.md 是普通引用。\n"              # 见 is NOT a destination verb
      )
    w(repo, "shared/c5-bare.md",
      "# C5\n"
      "见 invariants.md。\n"                                # same-dir? no (invariants is in sub/) -> BARE unique
      "见 guide.md。\n"                                     # two guide.md -> [裸指针·二义]
      )
    w(repo, "shared/c6-external.md",
      "# C6\n"
      "登记 governance/miss-log.md 的缺口。\n"              # via --external-map governance=<repo>/external/governance
      "登记 governance/no-such.md 的缺口。\n"              # external-map prefix but file missing -> dangling
      )
    w(repo, "outputs/report.md",
      "# Report\n"
      "见 docs/vanished.md。\n"
      "[link](gone-link.md)\n"
      "[ok](../shared/decisions.md)\n"
      )
    w(repo, "shared/c7-gaps.md",
      "# C7\n"
      "\n"
      "## 1. Reachable\n"
      "\n"
      "见 ACCOUNT-STORAGE-MODEL §2。\n"                  # stem only under deep/ -> L807 walk hit
      "见 R3。\n"                                        # bare alias in a heading -> L810 ALIAS branch
      "见 stale/wrong/DRIFTED-FILE.md。\n"               # dir prefix drifted, basename unique -> L833
      "折叠入本文件 §1。\n"                               # bare-section destination, reachable -> silent
      "折叠入本文件 §9。\n"                               # bare-section destination, missing, no file pointer -> [去向不可达]
      "来源：原 docs/src-old.md，权威入 R3。\n"           # bare-alias destination reachable -> L945-947
      "来源：原 docs/src-old.md，权威入 R5。\n"           # bare-alias destination missing -> L941
      "来源：原 docs/src-old.md，折叠入 docs/with-sections.md R3。\n"  # .md + alias anchor -> L913-914
      "来源：原 docs/src-old.md，折叠入 somewhere-else。\n"  # non-file destination -> L948
      "来源：原 docs/src-old.md，折叠入 docs/with-sections.md R3。\n"  # .md + alias anchor -> L913-914
      "来源：原 docs/src-old.md，折叠入 docs/no-such-dest.md §1。\n"   # destination file missing -> L920
      "来源：原 docs/src-old.md，折叠入 spec.md §1。\n"   # destination file BARE (dup-a/dup-b) -> L922
      "来源：原 docs/src-old.md，折叠入 ui-99 R3。\n"     # ui stem not found -> L941
      "见 docs/old-name.md 已删除（再次引用）。\n"         # same target twice -> deletion cache L687
      "见 ADR-0002 再次引用。\n"                          # heading-only alias twice -> alias cache L720
      "见 https://example.com/x.md。\n"                   # URL -> L982
      "见 <placeholder>.md。\n"                           # placeholder -> L986
      "见 SUMMARY.md。\n"                                 # generated-artifact name -> L988
      "见 expected/*.audit-report.md。\n"                 # glob target -> skipped (nothing to resolve)
      "见 out/dirty.evidence.md。\n"                      # dotted stem under out/ -> generated artifact, silent
      "见 docs/multi.part.md §1。\n"                      # dotted stem under docs/ -> OK with section check
      "文件名 `<报告基名>.landing-plan.md`，与报告同目录。\n"  # placeholder template tail after '>' -> skipped
      )
    w(repo, "internal/narr.md", "# N\n\n字段对齐 docs/schemas.md。\n原来是 X，之前用 Y。\n")
    w(repo, "charts/values.yaml",
      "# values\n"
      "# 原来是 X\n"
      'skip_paths: ["**/*.md", "**/*.txt"]\n'          # glob contains '/*' but yaml has no block comment -> silent
      'glob_note: ["**/*.md"]  # v24 新增\n'           # glob + real '#' comment -> only the comment is read
      '# 见 .hidden-notes.md\n')                       # leading-dot file name is extracted whole -> dangling
    # Python: the tokenizer separates real comments from '#' inside string
    # literals, and docstrings (documentation inside the code) from one-line
    # string values. Docstrings get error-level markers and pointer checks,
    # not the recall-level principle markers.
    w(repo, "internal/tool.py",
      '"""Tool.\n'
      '\n'
      'Step label（v12—— ci 映射须有可核对步骤名）。\n'   # docstring iteration label -> error
      'Points at docs/gone-doc.md that no longer exists.\n'      # docstring dangling pointer
      'Procedure: 先解析再校验，然后落盘。\n'                   # recall label must NOT fire in docstring
      '"""\n'
      '# comment label（v13 补）。\n'                            # # comment iteration label -> error
      'X = "# inside a string value v14 新增"\n'                 # string value, not a comment -> silent
      'Y = "single-line string v15 新增"\n'                       # not a docstring, no # -> silent
      'W = "a # b"  # v16 新增 after a string containing #\n')    # real comment after '#' in a string -> full text
    # Shell: quotes are masked so '#' inside "..." / '...' is not a comment.
    w(repo, "internal/deploy.sh",
      'X="v17 新增"\n'                                 # no '#' outside quotes -> silent
      'echo "# v18 新增"\n'                             # '#' inside double quotes -> silent
      "echo '# v19 新增'\n"                            # '#' inside single quotes -> silent
      'echo "a # b"  # v20 新增\n'                      # real comment after a quoted '#' -> error
      'echo "unterminated # v21 新增\n'                 # unterminated quote masks the rest -> silent
      'echo foo#bar # v22 新增\n'                      # word-'#' skipped, later real comment -> error
      '# v23 新增\n'                                   # plain comment -> error
      'echo "done"  # 见 out/dirty.evidence.md\n')     # dotted-stem pointer inside a real comment -> OK

    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "add")

    # --- deletions that create history records -------------------------
    git(repo, "rm", "-q", "docs/old-name.md", "plans/old-plan.md", "plans/gone-2.md",
        "deep/runner-reflux-spec.md", "docs/runner-auth.md", "shared/runner-auth.md")
    git(repo, "commit", "-q", "-m", "delete")

    # --- a directory outside any git repo: no deletion record to ask ----
    nogit = os.path.join(dest, "nogit")
    os.makedirs(nogit)
    w(nogit, "adr/ADR-0007-x.md", "# ADR-0007\n")
    w(nogit, "free.md", "# Free\n\n见 ADR-0007。\n见 docs/old-name.md（已删除）。\n")
    return repo, sib, nogit


if __name__ == "__main__":
    if len(sys.argv) != 2 or os.path.exists(sys.argv[1]):
        print(__doc__)
        sys.exit(2)
    r, s, n = build(sys.argv[1])
    print(f"repo={r}\nsibling={s}\nnogit={n}")
