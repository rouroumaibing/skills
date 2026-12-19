#!/usr/bin/env python3
"""Detect change-narrative comments / doc lines that violate the
clean-change-comments convention.

The script only *flags* candidates for human review — it never edits files.
False positives are expected and acceptable, because the goal is to surface
lines worth a second look, not to auto-delete.

Usage:
    python detect_change_narrative.py <file-or-dir> [--json] [--ext go,ts,py,md,mjs,vue,makefile,sql,yaml,sh]
    python detect_change_narrative.py <file-or-dir> --diff [BASE]   # only lines added by git diff BASE (default HEAD)

In --diff mode every newly-added comment line is flagged as a candidate that
must be classified against the why-comment exception (防回退 / 非直觉约束) or removed;
lines matching a narration marker are labeled with that marker.

Recall-only `[待归类]` labels surface comment shapes for human classification;
they are never error-level judgements. Exit code is 0 when no candidates
are found, 1 when at least one is found (CI soft check).

Markdown timeline detection: a status/progress document body is a snapshot of
*current* state, not a journal. Date-led entries (header verification trails,
date annotations attached to rows/sections, appended wrap-up log blocks) are
change-history material misplaced into the body. They are judged structurally
(date-led lines after stripping markdown decoration; any date outside the
变更历史 section and outside file names), not lexically — a journal entry
often contains none of the narration marker words.

Record-type documents (audit reports, dated ops logs, evidence notes — file
name carries a date, or the file lives under log/audits/evidence-like dirs)
are themselves the legitimate carrier of history: as whole files they are
exempt from the snapshot rules and are not flagged.

HTML/XML/Vue coverage: HTML `<!-- -->` comments, `//` and `/* */` inside
`<script>` blocks, and `/* */` inside `<style>` blocks are scanned for the
narration markers and date-annotation recall; additionally every raw line of
an HTML-like file gets a date-annotation recall (`[日期标注][正文]`) so dates
embedded in visible text / JS strings (prototypes are often used as living
docs) surface for review. Sample-data dates in UI mocks will hit — human
filters, by design.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import re
import sys
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Change-narrative marker patterns: conservative transitions ("was X, now Y") only.
# ---------------------------------------------------------------------------
MARKERS: List[re.Pattern[str]] = [
    # original-state narration
    re.compile(r"原来是|原是|原本|原先|起初|以前是|之前是|以前用|之前用|以前这里|之前一直"),
    # change-action narration
    re.compile(r"改为|改成|修改为|已改|改成了|改为了|换成了|替换成|替换为|由[一-龥]+改|从[一-龥]+改"),
    # stop / deprecate narration
    re.compile(r"不再|已不再|不再使用|不再支持|不再需要|已废弃|已弃用|废弃|弃用|过时|旧版|老版本|老做法|旧做法|旧逻辑|旧实现|老的实现"),
    # replace-instruction narration
    re.compile(r"禁止.{0,6}改用|改用|不要再用|切勿|不要再|不应该再|禁止再|须改用|统一改用"),
    # action-retrospective narration
    re.compile(r"新增了|添加了?|删除了?|移除了?|重构了?|优化了?|重写了?|调整为|迁移到|迁到|升级到|已修复|修复了|修复之前|修复后"),
    # English equivalents
    re.compile(r"previously|used to|was using|changed from|no longer|deprecated|refactored|migrated to|replaced with|now uses|instead of", re.IGNORECASE),
]

# Decision-date leak: dates belong only in 变更历史/CHANGELOG; both word-date orders match.
DECISION_DATE_RE = re.compile(
    r"[（(][^）)\n]{0,18}?20\d\d-\d\d-\d\d[^）)\n]{0,18}?"
    r"(裁定|修正|拍板|设计已定|设计裁定|决策|已定|钢人裁定|落地|已落地)"
    r"[^）)\n]{0,10}?[）)]"
    r"|"
    r"[（(][^）)\n]{0,10}?(裁定|修正|拍板|设计已定|设计裁定|决策|已定|钢人裁定|落地|已落地)"
    r"[^）)\n]{0,18}?20\d\d-\d\d-\d\d[^）)\n]{0,18}?[）)]"
)
# Bare date inside parentheses in body/status-lines (e.g. `状态（2026-10-20）`)
# — also a decision-date leak when no changelog context surrounds it.
BARE_DATE_RE = re.compile(r"[（(]20\d\d-\d\d-\d\d[）)]")
# A heading (title / subtitle / section) must never carry a date in parentheses.
HEADING_DATE_RE = re.compile(r"[（(]20\d\d-\d\d-\d\d")
# Internal iteration label: ``v12：`` / ``v10 加固`` / ``（v14 新增）`` / ``v12 升格``.
# The number is the skill's own round counter, which a first-time reader cannot
# decode; the rule id and reason beside it are the real content. Only the
# unambiguous shapes are here: ``vN`` followed by a narration symbol. A colon
# directly followed by an identifier char is a key/value separator
# (``enc:v1:abc``), not narration. Bare ``（v1）`` stays recall-level because a
# schema contract version and an iteration label look identical on one line.
ITERATION_LABEL_RE = re.compile(
    r"\bv\d{1,2}\s*(?:[：:](?![A-Za-z0-9])|——|前|后|起|新增|补|升格|扩充|加固|对齐)")
MARKERS.extend([DECISION_DATE_RE, BARE_DATE_RE, ITERATION_LABEL_RE])

# ---------------------------------------------------------------------------
# Markdown timeline detection: the body of a status/progress document is a
# snapshot of current state. Date-led entries are journal lines, not prose —
# judged structurally (shape), not lexically (marker words), because a dated
# journal entry usually contains none of the narration markers above.
# ---------------------------------------------------------------------------
DATE_TOKEN_RE = re.compile(r"20\d\d[-/年]\d{1,2}[-/月]\d{1,2}日?")
# Dates embedded in file names / evidence stamps are references, not timeline
# narration (e.g. `UI-VERIFICATION-2026-11-21.md`, `gate-evidence/20261124T094214Z`).
FILENAME_DATE_RE = re.compile(
    r"[A-Za-z0-9_][A-Za-z0-9_.\-]*20\d\d[-/]\d{2}[-/]\d{2}[A-Za-z0-9_.\-]*"
    r"|\b\d{8}T\d{6}Z?\b"
)
# Leading markdown decoration: blockquote / heading / bullet / ordered item.
_MD_LEAD_RE = re.compile(
    r"^(?:\s{0,3}>)?(?:\s{0,3}#{1,6}\s)?(?:\s{0,3}[-*+]\s)?(?:\s{0,3}\d+[.、]\s)?\s*"
)
TIMELINE_LABEL = "[时间线叙事]"
DATE_NOTE_LABEL = "[日期标注]"

# Record-type documents: the whole file is history, a legitimate carrier —
# exempt from the snapshot rules. Detected by a date in the file name or by
# living under a log / audits / evidence style directory.
RECORD_DIRS = {"log", "logs", "audits", "evidence", "records", "retrospectives"}


def _is_record_doc(path: str, ext: str) -> bool:
    if ext not in MD_EXTS:
        return False
    parts = path.replace("\\", "/").split("/")[:-1]
    if any(p.lower() in RECORD_DIRS for p in parts):
        return True
    name = os.path.basename(path).lower()
    if re.search(r"20\d\d-\d\d-\d\d", name):
        return True
    # changelog / history files are the legitimate carrier of history pointers
    return bool(re.search(r"(changelog|change_log|history|releases?|决策记录|变更历史)", name))


def _strip_md_lead(text: str) -> str:
    """Strip leading markdown decoration (quote/heading/bullet/number/bold)."""
    return _MD_LEAD_RE.sub("", text, count=1).lstrip("*").strip()


def _md_timeline_label(text: str) -> Optional[str]:
    """Date-led entry (after stripping decoration) = journal line, not prose."""
    return TIMELINE_LABEL if DATE_TOKEN_RE.match(_strip_md_lead(text)) else None


def _has_date_outside_filename(text: str) -> bool:
    """A bare date in md body (outside file-name-like spans) = date annotation."""
    return bool(DATE_TOKEN_RE.search(FILENAME_DATE_RE.sub("", text)))


# ---------------------------------------------------------------------------
# Config-comment markers: config comments describe only user-facing fields, not internals.
# ---------------------------------------------------------------------------
CONFIG_EXTS = {"yaml", "yml", "toml", "ini", "cfg"}
CONFIG_VERBOSE_MARKERS: List[re.Pattern[str]] = [
    re.compile(r"顺序[：:].*[→>]"),                  # detection order with arrows = internal algorithm
    re.compile(r"NODE_IP|POD_IP"),                   # concrete internal env var names
    re.compile(r"默认路由出口"),                        # internal detection mechanism
    re.compile(r"探测失败兜底|失败兜底|兜底监听"),          # fallback-logic narration
    re.compile(r"bind-interfaces|listen-address"),    # dnsmasq internal fragments
    re.compile(r"restrict default|fudge \d"),         # ntp internal fragments
    re.compile(r"k8s 环境变量|环境变量（|环境变量\)"),       # internal env-var explanation
    re.compile(r"匹配语义|相邻新增行|已知盲区|白名单会漏检|历史教训|探测顺序|目录名跳过"),
]

# Recall-only markers: mechanically matchable, but whether a comment is
# justified is a human call, so these never become error-level hits.
PRINCIPLE_MARKERS: List[Tuple[str, re.Pattern[str]]] = [
    ("[指路导读]", re.compile(r"见\s*README|详见|参见|见下|见上|见\s*docstring|无需配置|see README|refer to", re.I)),
    ("[实现复述]", re.compile(r"遍历|依次|逐行|逐项|先.{0,24}再|然后|最后|拼接|折叠空白|兜底|回退到")),
    ("[时间/版本标记]", re.compile(r"[（(]\s*v\d{1,2}\b|20\d\d-\d\d-\d\d|解析值")),
]
LONG_COMMENT_BLOCK_MIN = 4

# ---------------------------------------------------------------------------
# Dangling doc pointers (`[悬空指针]`): a comment / body line that points at a
# doc target (``xxx.md``, ``ADR-NNNN``, ``见 <path>``) whose file no longer
# exists is flagged. A live pointer and a dead one are lexically identical, so
# this needs a filesystem truth check, not a word match. Resolution bases: the
# scanned file's dir, its git root, any docs/ dir under it, and every root
# given via ``--repo-root`` (repeatable). Pointers into a sibling repo (a code
# repo's comments citing the docs repo) must be scanned with that repo passed
# as ``--repo-root``, or every one of them is misreported. A directory-prefixed
# pointer whose file exists under any base counts as alive (stale prefix, not
# dangling); a bare file name gets no such fallback. Exempt: lines carrying
# history wording (已删档 / git 历史), sections named 变更历史 / CHANGELOG / ADR,
# record-type documents, URLs, placeholder names, runtime-generated artifacts.
# ---------------------------------------------------------------------------
DANGLING_LABEL = "[悬空指针]"
# Additional repository roots supplied via --repo-root. A pointer in a code
# repo often targets a sibling docs repo; without these the resolver only
# sees the scanned file's own repo and misreports every cross-repo pointer.
EXTRA_REPO_ROOTS: List[str] = []
# Resolution outcomes for a doc pointer. A pointer is not a yes/no question:
# the same written path can assert "this repo has it", "a sibling repo has
# it", "a record with this number exists", or "it used to exist and its
# content went to X". Each gets its own label so a reader can act on the
# label without re-deriving the nature from the path shape.
RES_OK = "OK"                            # resolves to a file
RES_BARE = "BARE"                        # bare name; file exists somewhere in a root
RES_EXTERNAL = "EXTERNAL"                # matched --external-map
RES_ALIAS = "ALIAS"                      # numbered record found in a heading / anchor
RES_HISTORICAL = "HISTORICAL"            # history wording + git deletion record
RES_HISTORICAL_UNTRACKED = "HISTORICAL_UNTRACKED"  # history wording, no git record
RES_DANGLING = "DANGLING"                # exists nowhere, no history claim
BARE_POINTER_LABEL = "[裸指针]"
BARE_AMBIGUOUS_LABEL = "[裸指针·二义]"
EXTERNAL_POINTER_LABEL = "[跨仓指针]"
ALIAS_POINTER_LABEL = "[编号别名]"
HISTORICAL_POINTER_LABEL = "[历史指针]"
UNTRACKED_POINTER_LABEL = "[历史指针·未入库]"
DESTINATION_LABEL = "[去向不可达]"
SECTION_LABEL = "[章节不存在]"
# Info-level pointer labels: the pointer is legitimate; the label only makes
# its nature visible. Everything else (including the wording channels) is a
# candidate the reader must act on.
INFO_LABELS = frozenset({BARE_POINTER_LABEL, EXTERNAL_POINTER_LABEL, ALIAS_POINTER_LABEL, HISTORICAL_POINTER_LABEL, SECTION_LABEL})


def _is_info(pattern: str) -> bool:
    """True if *pattern* starts with an info-level pointer label."""
    return any(pattern.startswith(lbl) for lbl in INFO_LABELS)
# Named external locations supplied via --external-map name=dir (repeatable).
# A pointer whose written path starts with *name* resolves against *dir*, e.g.
# ``--external-map governance=../sibling/governance`` resolves
# ``governance/miss-log.md``. Matched pointers are info-level, not errors.
EXTERNAL_MAP: Dict[str, str] = {}
# Line-level history wording. A pointer on a line carrying one of these phrases
# asserts "this file used to exist; it was removed / folded into X", so absence
# is the expected outcome, not the error. The claim is verified against git:
# a deletion record makes it HISTORICAL, no record makes it UNTRACKED.
HISTORICAL_POINTER_RE = re.compile(
    r"已删档|已删除|已删\b|已归档|已迁移|已合并|已废弃|已拆分|已重命名|已移动|已取代"
    r"|已由.{0,12}取代|已清理|已折叠|折叠入|折叠到|闭环后|来源[:：]\s*原|原\s*`|此前的|旧文档"
    r"|git 历史|git log|历史提交|可在历史中|历史可查")
# Subset of history wording that claims the content MOVED rather than was
# deleted. A move leaves no deletion commit, so git cannot back it; the claim
# is checked by whether the stated destination is reachable instead.
MOVED_POINTER_RE = re.compile(
    r"已迁移|迁移到|迁到|已移动|已重命名|折叠入|折叠到|已并入|并入|闭环后|权威入|权威见")
# Numbered-record aliases: ADR-002 / N-33 / O-22 / G-13 / UI-V02 / R5. The number
# lives in a heading or a table row rather than in a file name, so file existence
# cannot answer; the alias is searched for in headings and explicit anchors.
ALIAS_RE = re.compile(
    r"^(?:(?P<prefix>ADR|N|O|G|UI-V|UI|TD|R)-?(?P<num>\d{1,3}(?:\.\d+)?[a-z]?)|(?P<bare>R\d{1,2}))$", re.I)
# Upper-case document stem written without ``.md``: CONSOLE-UI-DESIGN,
# ACCOUNT-PERMISSION-MODEL. Two or more hyphen-separated upper-case words.
_STEM_RE = re.compile(r"^[A-Z0-9]+(?:-[A-Z0-9]+)+$")
# Where a history pointer says its content went: 权威入 X / 折叠入 Y / 见 Z.
# The destination is checked for reachability: a file that exists, plus (when
# written) a section number or record alias that exists inside that file.
DESTINATION_RE = re.compile(
    r"(?:权威入|权威见|已并入|并入|折叠入|折叠到|迁移至|迁移到|迁至|迁到)\s*"
    r"(?:本文件|本文档|本文)?\s*[`\"「《]?"
    # The anchor may sit after a closing backtick: ``X.md` R5`` / ``X.md` §99``.
    # The optional group is non-capturing and the backtick is not part of dest.
    r"(?P<dest>[\w./-]+\.md)(?:[`\u2019]?\s*(?P<anchor>(?:§|#)[\w.]+|ui-\d{2}(?:-[\w-]+)?(?:\s+R\d{1,2})?|[A-Za-z]*-?R\d{1,2}|§[\w.]+))?"
    r"|(?P<dest2>ui-\d{2}(?:-[\w-]+)?(?:\s+R\d{1,2})?|[A-Za-z]*-?R\d{1,2}|§[\w.]+)")
# (git_root, target) -> has a deletion commit. Populated lazily per run.
_DELETION_CACHE: Dict[tuple, bool] = {}
# (root, alias) -> alias found in a heading. Populated lazily per run.
_ALIAS_CACHE: Dict[tuple, bool] = {}
# doc-shaped targets: markdown / adoc / rst files, or ADR ids
# A doc pointer is written three ways: with an extension (``x.md``), as an ADR
# id, or as an upper-case document stem followed by a section (``CONSOLE-P2-
# UX-DESIGN §2.2`` in a heading parenthesis). The third carries no extension,
# so the stem plus the ``§`` is what makes it a pointer rather than a word.
DOC_POINTER_RE = re.compile(
    r"(?P<pre>见|详见|参见|参考|详见于|参见自)?[\s《「\"'`(]*"
    r"(?P<target>(?:[\w./-]+/)?\.?[\w-][\w.-]*\.(?:md|markdown|adoc|rst)|ADR-\d{3,4}"
    r"|(?=[A-Z0-9]+(?:-[A-Z0-9]+){2,}\s*[)\]]?\s*§)[A-Z0-9]+(?:-[A-Z0-9]+)+)"
    r"(?:[\s》」\"'`)]*(?P<sec>§[\w.]+|#[\w-]+))?")
# Placeholders / generic references are not real paths.
DANGLING_PLACEHOLDER_RE = re.compile(
    r"^(xxx|yyy|zzz|<[^>]+>|\*|README|CHANGELOG|LICENSE|CLAUDE\.md|AGENTS\.md|MAINTAINERS\.md)$"
    r"|^(xxx|yyy|zzz|<[^>]+>)"
    # CJK names are generic prose (报告.md / 计划.md), not repo files; a slash
    # chain of two generic names (README/CLAUDE.md) is a category, not a path.
    r"|[\u4e00-\u9fff]"
    r"|^[A-Za-z]+/(README|CHANGELOG|LICENSE|CLAUDE\.md|AGENTS\.md|MAINTAINERS\.md)$"
    # explicit sample names: one-letter files, skill-name / foo-bar style
    r"|^[a-z](?:\.md)?$|^(skill|foo|bar|baz|example|sample|widget)[-.]"
    # remnant of a placeholder product name: ``<组件名>-PRD.md`` -> ``-PRD.md``
    r"|^-"
    # dot dirs belong to host platforms (.github/, .cursor/), not this repo
    r"|^\.[\w-]+/", re.I)
# Generated-artifact pointers: skill docs describe files that will exist only
# after the skill runs (outputs/, NN-prefixed deliverables, UPPER_CASE design
# docs, docsify sidebars). They are not dangling — they are forward refs.
DANGLING_GENERATED_RE = re.compile(
    r"^(outputs?|output|reports?|artifacts?|dist|build|target|tmp|out|\.cache)/"
    r"|^[0-9]{2}-[\w-]+\.md$"          # 00-index.md / 03-jobs-from-sites.md
    # Only a single upper-case word is a generated artifact name. A hyphenated
    # upper-case stem (DESIGN-SPEC.md, CONSOLE-UI-ROADMAP.md) is a document
    # name and must be resolved like any pointer.
    r"|^[A-Z][A-Z0-9]{2,}\.md$"         # DESIGN.md / REVIEW.md / STATUS.md
    r"|^_sidebar\.md$|^index\.md$")
# Glob characters in a target make it a pattern (``docs/*.md``), not a pointer.
GLOB_TARGET_RE = re.compile(r"[*?\[]")
# section headings under which pointers are history by definition
DANGLING_EXEMPT_HEADINGS = re.compile(
    r"^(变更历史|变更记录|修订记录|修订历史|Changelog|CHANGELOG|History|历史记录|决策记录|ADR|Architecture Decision)", re.I)

# Headings whose *content* is a legitimate home for history/decisions — skip
# their bodies when scanning Markdown.
SKIP_SECTION_RE = re.compile(
    r"变更记录|变更历史|更新日志|changelog|决策记录|决策日志|decision|adr|架构决策",
    re.IGNORECASE,
)

# Comment styles by file extension.
LINE_COMMENT = {
    "go": "//", "ts": "//", "tsx": "//", "js": "//", "jsx": "//",
    "mjs": "//", "cjs": "//",
    "java": "//", "c": "//", "cpp": "//", "h": "//", "cs": "//",
    "swift": "//", "rs": "//", "scala": "//", "kt": "//", "m": "//",
    "py": "#", "sh": "#", "bash": "#", "makefile": "#", "yml": "#", "yaml": "#",
    "toml": "#", "cfg": "#", "ini": "#", "dockerfile": "#", "rb": "#",
    "pl": "#", "r": "#",
    "sql": "--", "lua": "--",
    "tex": "%",
}
BLOCK_COMMENT = {"go", "ts", "tsx", "js", "jsx", "mjs", "cjs",
                 "java", "c", "cpp", "h", "cs", "swift", "rs", "scala", "kt", "m",
                 "sql"}  # MySQL / PostgreSQL also accept /* */ beside --
HTML_LIKE = {"html", "htm", "xml", "vue"}
# Shell dialects get quote masking in _comment_text: '#' inside quotes is
# content, not a comment start.
SHELL_EXTS = {"sh", "bash"}

# Makefiles are matched by filename (they usually have no extension), not by
# extension. They use "#" comments, same as shell.
MAKE_NAMES = {"makefile", "gnumakefile", "kbuild"}
MD_EXTS = {"md", "markdown"}

DEFAULT_EXTS = sorted(set(LINE_COMMENT) | BLOCK_COMMENT | HTML_LIKE | MD_EXTS
                      | {"sql", "lua", "tex"})

SKIP_DIRS = {".git", "node_modules", "vendor", "dist", "build",
             "__pycache__", "target", ".next", ".workbuddy"}


def _ext_of(path: str) -> str:
    """Return the scan key for a path.

    Uses the file extension, except for Makefiles which are matched by
    basename (they usually have no extension).
    """
    base = os.path.basename(path).lower()
    if base in MAKE_NAMES:
        return "makefile"
    return path.rsplit(".", 1)[-1].lower() if "." in path else ""


@dataclass
class Hit:
    path: str
    line_no: int
    pattern: str
    text: str


def _strip_block(text: str) -> str:
    """Pull /* ... */ content out of a code line (single-line blocks)."""
    out = []
    for m in re.finditer(r"/\*(.*?)\*/", text):
        out.append(m.group(1))
    return "\n".join(out) if out else ""


def _py_tokens(lines: List[str]):
    """Tokenize Python source once and return ``(comment, docstring)`` line lists.

    ``comment`` is every ``#`` comment with the marker stripped, and only real
    comments: a ``#`` inside a string literal is a STRING token, not a COMMENT
    token, so ``X = "# v1 新增"`` yields no comment and ``W = "a # b"  # note``
    yields ``note`` in full instead of being cut at the ``#`` inside the string.
    ``docstring`` is every line inside a multi-line string literal with prefix
    letters and quotes stripped; single-line strings are values (a format, a
    regex), not documentation. A file that does not tokenize returns ``None``
    and the caller falls back to the line-based extractor.

    The tokenizer is the only thing that knows where a string ends and a
    comment begins; a regex over the line cannot, which is why this exists.
    """
    import io
    import token as _token
    import tokenize
    comments: List[Tuple[int, str]] = []
    docs: List[Tuple[int, str]] = []
    try:
        toks = list(tokenize.generate_tokens(io.StringIO("\n".join(lines)).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None
    for tok in toks:
        if tok.type == _token.COMMENT:
            body = tok.string[1:].strip()
            if body:
                comments.append((tok.start[0], body))
            continue
        if tok.type != _token.STRING:
            continue
        s = tok.string
        # A docstring spans source lines; a quoted chunk that merely contains
        # ``"""`` as text (a fixture builder writing a docstring as data) is a
        # single-line token and is not documentation of the file being scanned.
        if tok.end[0] == tok.start[0]:
            continue
        if not re.match(r"^[A-Za-z]{0,2}(\"\"\"|''')", s):
            continue
        start = tok.start[0]
        rows = s.splitlines()
        for offset, raw in enumerate(rows):
            body = raw
            if offset == 0:
                body = re.sub(r"^[A-Za-z]{0,2}(\"\"\"|''')", "", body)
            if offset == len(rows) - 1:
                body = re.sub(r"(\"\"\"|''')\s*$", "", body)
            body = body.strip()
            if body:
                docs.append((start + offset, body))
    return comments, docs


def _sh_quote_mask(line: str) -> str:
    """Mask string-literal content in a shell line so ``#`` inside quotes is
    not taken as a comment start.

    Tracks ``"..."`` and ``'...'`` pairs and backslash escapes. Single quotes
    in POSIX shell do not honour backslash escapes, so the backslash rule only
    applies inside double quotes. Returns the line with quoted content replaced
    by ``x`` characters of the same length (same offsets). An unterminated quote
    leaves the rest of the line masked: a ``#`` there is not a comment either,
    so masking is the safe side.
    """
    out: List[str] = []
    quote: Optional[str] = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote == '"':
            if ch == "\\" and i + 1 < n:
                out.append("x"); out.append("x")
                i += 2
                continue
            if ch == '"':
                quote = None
                out.append(ch)
            else:
                out.append("x")
        elif quote == "'":
            if ch == "'":
                quote = None
                out.append(ch)
            else:
                out.append("x")
        else:
            if ch == '"' or ch == "'":
                quote = ch
                out.append(ch)
            elif ch == "\\" and i + 1 < n:
                out.append(ch); out.append(line[i + 1])
                i += 2
                continue
            else:
                out.append(ch)
        i += 1
    return "".join(out)


def _comment_text(code_line: str, ext: str) -> str:
    """Best-effort extraction of comment text from a code line.

    Returns the concatenated comment portions; empty string if none found.
    Not string-literal aware — good enough for flagging, since every hit is
    reviewed by a human. Shell (sh / bash) is the one exception: there a ``#``
    inside quotes is common (``echo "# not a comment"``) and the line-level
    extractor would report the quoted tail as a comment, so quotes are masked
    first by :func:`_sh_quote_mask`.
    """
    line = code_line
    parts: List[str] = []

    if ext in HTML_LIKE:
        for m in re.finditer(r"<!--(.*?)-->", line):
            parts.append(m.group(1))
        return "\n".join(parts)

    # Block comment content first, only for languages that have ``/* */``.
    # The extractor must not guess the syntax from the content: a YAML /
    # shell / TOML glob such as ``**/*.md`` contains ``/*`` and would be read
    # as a block comment — and the line would be rewritten around it — in a
    # language that has no block comments at all.
    blk = _strip_block(line) if ext in BLOCK_COMMENT else ""
    if blk:
        parts.append(blk)
        line = re.sub(r"/\*.*?\*/", " ", line)

    marker = LINE_COMMENT.get(ext)
    if marker:
        # avoid treating "://" / "http://" / "file://" as a comment start
        # by temporarily masking url-like sequences
        masked = re.sub(r"(https?|file)://", lambda m: m.group(0).replace("//", "§§"), line)
        if ext in SHELL_EXTS:
            masked = _sh_quote_mask(masked)
        idx = masked.find(marker)
        while idx != -1:
            # ensure not inside a word for '#' style (e.g. "#" in "foo#bar");
            # a '#' glued to a word is not a comment start, but a later one
            # on the same line may be — keep looking.
            if marker == "#" and idx > 0 and (line[idx - 1].isalnum() or line[idx - 1] == "_"):
                idx = masked.find(marker, idx + 1)
                continue
            parts.append(line[idx + len(marker):])
            break

    return "\n".join(p.strip() for p in parts if p.strip())


def _md_bodies(lines: List[str]):
    """Yield (line_no, text) for non-skipped markdown bodies.

    Tracks headings; skips the body of sections whose heading matches
    SKIP_SECTION_RE (变更记录 / 决策记录 / CHANGELOG / ADR ...).
    Headings that carry a date (parenthesized or date-led) are also yielded —
    a heading must not carry decision dates, and a date-led heading is a
    journal section header, not current-state prose.
    """
    skipping = False
    for i, raw in enumerate(lines, start=1):
        heading = re.match(r"^#{1,6}\s+(.*)$", raw)
        if heading:
            title = heading.group(1)
            skipping = bool(SKIP_SECTION_RE.search(title))
            # A heading date belongs in 变更历史, never in the title; a
            # date-led heading is a timeline section header — both get yielded
            # so the marker passes can label them.
            if not skipping and (HEADING_DATE_RE.search(title)
                                 or DATE_TOKEN_RE.match(title.strip().lstrip("*"))):
                yield i, raw
            continue
        # setext heading (underline of = or -)
        if re.match(r"^[-=]{3,}\s*$", raw.strip()):
            continue
        if skipping:
            continue
        yield i, raw


def _scan_markup(lines: List[str]):
    """For HTML/XML/Vue files: scan `<!-- -->` HTML comments anywhere, plus
    `//` and `/* */` comments inside <script> blocks and `/* */` inside
    <style> blocks. Yields (line_no, comment_text) with real file line
    numbers so hits stay traceable.

    Prototypes are often used as living spec documents and accumulate dated
    annotations in CSS/JS comments — those are the comment layer, same as any
    code comment, and must not escape the scan.
    """
    in_script = False
    in_style = False
    for i, raw in enumerate(lines, start=1):
        line = raw
        # HTML comments anywhere in the file
        for m in re.finditer(r"<!--(.*?)-->", line):
            yield i, m.group(1)
        open_m = re.search(r"<script\b[^>]*>", line)
        close_m = re.search(r"</script\s*>", line)
        style_open = re.search(r"<style\b[^>]*>", line)
        style_close = re.search(r"</style\s*>", line)
        if open_m and not close_m:
            in_script = True
            ct = _comment_text(line[open_m.end():], "ts")
            if ct:
                yield i, ct
        elif close_m and not open_m:
            in_script = False
            ct = _comment_text(line[:close_m.start()], "ts")
            if ct:
                yield i, ct
        elif open_m and close_m:
            ct = _comment_text(line[open_m.end():close_m.start()], "ts")
            if ct:
                yield i, ct
        elif in_script:
            ct = _comment_text(line, "ts")
            if ct:
                yield i, ct
        elif style_open and not style_close:
            in_style = True
            blk = _strip_block(line[style_open.end():])
            if blk:
                yield i, blk
        elif style_close and not style_open:
            in_style = False
            blk = _strip_block(line[:style_close.start()])
            if blk:
                yield i, blk
        elif style_open and style_close:
            blk = _strip_block(line[style_open.end():style_close.start()])
            if blk:
                yield i, blk
        elif in_style:
            blk = _strip_block(line)
            if blk:
                yield i, blk


def _long_comment_blocks(lines: List[str], ext: str) -> List[int]:
    """First line of each run of >= N non-decorative comment lines."""
    if ext in MD_EXTS or ext == "vue":
        return []
    marker = LINE_COMMENT.get(ext, "#")
    allowed = set(marker + " -=*#")
    out: List[int] = []
    run: List[int] = []
    for i, raw in enumerate(lines, start=1):
        s = raw.strip()
        is_comment = s.startswith(marker)
        decorative = is_comment and set(s) <= allowed
        if is_comment and not decorative:
            run.append(i)
        else:
            if len(run) >= LONG_COMMENT_BLOCK_MIN:
                out.append(run[0])
            run = []
    if len(run) >= LONG_COMMENT_BLOCK_MIN:
        out.append(run[0])
    return out


def _md_hits(path: str, targets) -> List[Hit]:
    """Markdown body pass: timeline entries first (structural), then the
    lexical narration markers, then a recall-level date-annotation sweep.

    Order matters: a date-led journal line often also contains marker words,
    but its *defining* defect is the timeline shape, so that label wins.
    """
    hits: List[Hit] = []
    for line_no, text in targets:
        if not text:
            continue
        tl = _md_timeline_label(text)
        if tl:
            hits.append(Hit(path=path, line_no=line_no, pattern=tl, text=text.strip()))
            continue
        matched = next((p for p in MARKERS if p.search(text)), None)
        if matched:
            hits.append(Hit(path=path, line_no=line_no,
                            pattern=matched.pattern, text=text.strip()))
        elif _has_date_outside_filename(text):
            hits.append(Hit(path=path, line_no=line_no,
                            pattern=DATE_NOTE_LABEL, text=text.strip()))
    return hits


def scan_file(path: str, ext: str) -> List[Hit]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except OSError:
        return []

    hits: List[Hit] = []
    lines = content.splitlines()

    if ext in MD_EXTS:
        # Record-type documents (audit reports, dated ops logs, evidence
        # notes) are themselves the legitimate carrier of history — a whole
        # file of dated entries is not a snapshot violation. Exempt them.
        if not _is_record_doc(path, ext):
            hits.extend(_md_hits(path, _md_bodies(lines)))
    elif ext in HTML_LIKE:
        targets = list(_scan_markup(lines))
    else:
        targets = [(i, _comment_text(line, ext)) for i, line in enumerate(lines, start=1)]

    # Python: the tokenizer separates real comments from '#' inside string
    # literals, and docstrings (documentation inside the code, same layer as
    # a '#' comment) from single-line string values. Docstrings get the
    # error-level markers and the pointer check; the recall-level principle
    # markers deliberately stay off them, because describing a procedure is
    # what a docstring is for and [实现复述] would match on every one.
    # A file that does not tokenize falls back to the line-based extractor.
    doc_targets: List[Tuple[int, str]] = []
    if ext == "py":
        py = _py_tokens(lines)
        if py is not None:
            targets, doc_targets = py

    if ext not in MD_EXTS:
        for line_no, text in list(targets) + doc_targets:
            if not text:
                continue
            for pat in MARKERS:
                m = pat.search(text)
                if m:
                    hits.append(Hit(path=path, line_no=line_no,
                                    pattern=pat.pattern, text=text.strip()))
                    break  # one pattern label per line is enough

    # Config comments leaking implementation internals: flag only, never edit.
    if ext in CONFIG_EXTS:
        for line_no, text in targets:
            if not text:
                continue
            for pat in CONFIG_VERBOSE_MARKERS:
                if pat.search(text):
                    hits.append(Hit(path=path, line_no=line_no,
                                    pattern="[配置冗余]" + pat.pattern, text=text.strip()))
                    break

    # Recall only: surface code-comment shapes for human classification, never judge or edit.
    # Markdown bodies are prose, not comments, so principle markers do not apply there
    # (they get the dedicated timeline/date pass in _md_hits instead).
    reported = {h.line_no for h in hits}
    if ext not in MD_EXTS:
        for line_no, text in targets:
            if not text or line_no in reported:
                continue
            label = next((lbl for lbl, pat in PRINCIPLE_MARKERS if pat.search(text)), None)
            if label:
                hits.append(Hit(path=path, line_no=line_no,
                                pattern="[待归类]" + label, text=text.strip()))
                reported.add(line_no)
        for line_no in _long_comment_blocks(lines, ext):
            if line_no not in reported:
                hits.append(Hit(path=path, line_no=line_no,
                                pattern="[待归类][多行注释块]", text=lines[line_no - 1].strip()))

    # Dangling doc pointers: a live pointer and a dead one are lexically
    # identical; only a filesystem truth check can tell them apart. Runs on
    # comment text (code / config) and on markdown body lines alike.
    if ext in MD_EXTS:
        md_targets = [(i, l) for i, l in enumerate(lines, start=1)]
    else:
        md_targets = list(targets) + doc_targets
    # Pointer findings outrank wording findings on the same line: a line that
    # both narrates a change and points at a vanished file is a pointer
    # problem first. The pointer Hit replaces any wording Hit on that line.
    pointer_hits = _dangling_hits(path, md_targets)
    pointer_lines = {h.line_no for h in pointer_hits}
    hits = [h for h in hits if h.line_no not in pointer_lines]
    hits.extend(pointer_hits)

    # HTML-like recall: comment texts and raw lines carrying bare dates.
    # Prototypes double as living docs; dated annotations hidden in visible
    # text / JS strings must surface too. Sample-data dates will hit —
    # recall-only, human filters.
    if ext in HTML_LIKE:
        for line_no, text in targets:
            if not text or line_no in reported:
                continue
            if _has_date_outside_filename(text):
                hits.append(Hit(path=path, line_no=line_no,
                                pattern=DATE_NOTE_LABEL, text=text.strip()[:200]))
                reported.add(line_no)
        for line_no, raw in enumerate(lines, start=1):
            if line_no in reported:
                continue
            if _has_date_outside_filename(raw):
                hits.append(Hit(path=path, line_no=line_no,
                                pattern=DATE_NOTE_LABEL + "[正文]", text=raw.strip()[:200]))
                reported.add(line_no)
    return hits


def collect_paths(root: str, exts: List[str]) -> List[str]:
    results: List[str] = []
    if os.path.isfile(root):
        results.append(root)
        return results
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            ext = _ext_of(os.path.join(dirpath, fn))
            if ext in exts:
                results.append(os.path.join(dirpath, fn))
    return results


def _dangling_section_lines(lines: List[str]) -> set:
    """Line numbers that sit under an exempt (history / changelog / ADR) heading.

    A heading opens an exempt section; the next heading at the same or a
    shallower level closes it. Headings are markdown ``#`` lines only; other
    formats have no section structure worth parsing here.
    """
    out: set = set()
    exempt_level: Optional[int] = None
    in_fence = False
    for i, line in enumerate(lines, start=1):
        # Fenced code blocks hold sample paths by design; they are not
        # pointers into this repo. The fence line itself is not a pointer
        # either, so it is skipped along with the block.
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            out.add(i)
            continue
        if in_fence:
            out.add(i)
            continue
        m = re.match(r"^(#{1,6})\s+(.*)", line)
        if m:
            level = len(m.group(1))
            if exempt_level is not None and level <= exempt_level:
                exempt_level = None
            if DANGLING_EXEMPT_HEADINGS.match(m.group(2)):
                exempt_level = level
                out.add(i)
                continue
            continue
        if exempt_level is not None:
            out.add(i)
    return out


def _has_deletion_record(git_root: Optional[str], target: str) -> bool:
    """True if any commit under *git_root* deleted a path ending in *target*.

    History wording claims a file was removed; git is the only thing that can
    confirm it. Cached per (root, target) so a run touches git once per name.
    """
    if not git_root:
        return True  # no repo to ask: give the claim the benefit of the doubt
    key = (git_root, target)
    if key in _DELETION_CACHE:
        return _DELETION_CACHE[key]
    found = False
    try:
        proc = subprocess.run(
            ["git", "-C", git_root, "log", "--all", "--diff-filter=D", "--format=%h", "--", target],
            capture_output=True, text=True, timeout=30)
        found = bool(proc.stdout.strip())
        if not found:
            # The written path may carry a stale directory prefix, or be a bare
            # name whose file lived in a subdirectory. ``git log -- <name>``
            # only matches the repo root, so the basename is also asked for
            # anywhere under it.
            base = os.path.basename(target)
            if base:
                for spec in (base, ":(glob)**/" + base):
                    proc = subprocess.run(
                        ["git", "-C", git_root, "log", "--all", "--diff-filter=D", "--format=%h", "--", spec],
                        capture_output=True, text=True, timeout=30)
                    if proc.stdout.strip():
                        found = True
                        break
    except (OSError, subprocess.SubprocessError):
        found = True  # git unavailable: do not turn a tooling failure into a finding
    _DELETION_CACHE[key] = found
    return found


def _alias_in_headings(roots: List[str], alias: str) -> bool:
    """True if *alias* (e.g. ADR-002, R5) appears as a heading or anchor in any root."""
    needle = alias.upper()
    for root in roots:
        key = (root, needle)
        if key in _ALIAS_CACHE:
            if _ALIAS_CACHE[key]:
                return True
            continue
        found = False
        for dp, _dn, fns in os.walk(root):
            if ".git" in dp.split(os.sep):
                continue
            for fn in fns:
                if not fn.lower().endswith((".md", ".markdown", ".txt")):
                    continue
                try:
                    with open(os.path.join(dp, fn), "r", encoding="utf-8", errors="replace") as f:
                        for line in f:
                            s = line.strip()
                            if not s or s[0] not in "#<":
                                continue
                            if needle in s.upper():
                                found = True
                                break
                except OSError:
                    continue
                if found:
                    break
            if found:
                break
        _ALIAS_CACHE[key] = found
        if found:
            return True
    return False


def _resolve_pointer(target: str, scanned_path: str, git_root: Optional[str]) -> Tuple[str, str]:
    """Resolve *target* against the scanned file's repo and return ``(status, detail)``.

    Bases, in order: the scanned file's dir; then for each root (git root plus
    every ``--repo-root``) the root itself and any docs / adr-style dir under
    it. ``--external-map`` names are tried as a prefix. ADR ids match a file
    whose name carries the id. A directory-prefixed pointer whose prefix
    drifted is alive by basename fallback; a bare file name is BARE (alive but
    ambiguous) and never silently OK. When nothing resolves, a history claim on
    the line (checked by the caller) decides HISTORICAL vs DANGLING.
    """
    target = target.strip().rstrip("。；;，,）)》」")
    if not target:
        return RES_OK, ""
    roots = [r for r in [git_root, *EXTRA_REPO_ROOTS] if r]
    bases = [os.path.dirname(os.path.abspath(scanned_path))]
    for root in roots:
        bases.append(root)
        for cand in ("docs", "doc", "documentation", "adr", "ADRs", "decisions"):
            d = os.path.join(root, cand)
            if os.path.isdir(d):
                bases.append(d)
    # A bare file name that sits next to the scanned file is the ordinary
    # Markdown way of linking; it resolves, and only a bare name that is NOT
    # in the same directory is reported (BARE / BARE_AMBIGUOUS).
    if "/" not in target and os.path.exists(os.path.join(bases[0], target)):
        return RES_OK, os.path.join(bases[0], target)
    upper = target.upper()
    if upper.startswith("ADR-"):
        if not roots:
            return RES_OK, ""
        for root in roots:
            for dp, _dn, fns in os.walk(root):
                if ".git" in dp.split(os.sep):
                    continue
                hit = [fn for fn in fns if upper in fn.upper()]
                if hit:
                    return RES_OK, os.path.join(dp, hit[0])
        return RES_ALIAS if _alias_in_headings(roots, upper) else RES_DANGLING, ""
    if "/" in target:
        for b in bases:
            if os.path.exists(os.path.join(b, target)):
                return RES_OK, os.path.join(b, target)
    # Upper-case document stem (``CONSOLE-UI-DESIGN §2``): the file is the stem
    # plus ``.md``, looked up through the same bases as any ``.md`` pointer
    # before the pointer is treated as an alias or a bare name.
    if _STEM_RE.match(target):
        stem_file = target + ".md"
        for b in bases:
            if os.path.exists(os.path.join(b, stem_file)):
                return RES_OK, os.path.join(b, stem_file)
        for root in roots:
            for dp, _dn, fns in os.walk(root):
                if ".git" in dp.split(os.sep):
                    continue
                if stem_file in fns:
                    return RES_OK, os.path.join(dp, stem_file)
    # numbered alias (R5 / N-33 / UI-V02) that is not a file name
    if ALIAS_RE.match(target):
        return (RES_ALIAS if _alias_in_headings(roots, target) else RES_DANGLING), ""
    # --external-map: written path starts with a named location. Checked after
    # in-repo resolution so a same-named local file is never shadowed.
    for name, d in EXTERNAL_MAP.items():
        if target.startswith(name.rstrip("/") + "/"):
            rel = target[len(name.rstrip("/")) + 1:]
            for b in (d, *(os.path.join(d, c) for c in ("docs", "adr", "decisions") if os.path.isdir(os.path.join(d, c)))):
                if os.path.exists(os.path.join(b, rel)):
                    return RES_EXTERNAL, os.path.join(b, rel)
    base = os.path.basename(target)
    if not base or base.startswith((".", "*")):
        return RES_DANGLING, ""
    matches: List[str] = []
    for root in roots:
        for dp, _dn, fns in os.walk(root):
            if ".git" in dp.split(os.sep):
                continue
            if base in fns:
                matches.append(os.path.join(dp, base))
    if not matches:
        return RES_DANGLING, ""
    if "/" in target:
        # prefix drifted; file is alive
        return RES_OK, matches[0]
    return RES_BARE, "\n".join(matches)

def _dangling_line_hit(path: str, line_no: int, text: str, git_root: Optional[str]) -> Optional[Hit]:
    """Single-line form of the dangling check, for --diff mode.

    Diff mode sees one line at a time, so file-level (record doc) and
    section-level (history / changelog heading) exemptions are re-derived by
    reading the target file on demand; without this a changelog line would be
    flagged just because diff mode lacks whole-file context.
    """
    if not text:
        return None
    if _is_record_doc(path, _ext_of(path)):
        return None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            if line_no in _dangling_section_lines(f.read().splitlines()):
                return None
    except OSError:
        pass
    for target, sec, label in _dangling_targets(text, path, git_root):
        return Hit(path=path, line_no=line_no,
                   pattern=f"{label} target={target}{sec}", text=text.strip()[:200])
    return None


def _anchor_in_file(path: str, anchor: str) -> bool:
    """True if *anchor* (``§8.2``, ``R5``, ``ADR-002``) appears in *path*'s text."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            body = f.read()
    except OSError:
        return False
    a = anchor.strip()
    if a.startswith("§"):
        # A section number is a heading, so it is looked for on heading lines
        # only. Searching the whole body would let the destination sentence
        # itself (``折叠入本文件 §3``) vouch for the section it names.
        num = re.escape(a[1:].rstrip("."))
        for line in body.splitlines():
            s = line.lstrip()
            if not s.startswith("#"):
                continue
            # ``12`` must not match ``123``; a trailing ``.`` is the normal
            # heading-number terminator (``## 12. Decisions``), not a mismatch.
            if re.search(r"§\s*" + num + r"(?!\d)", s) or re.search(r"^#{1,6}\s+" + num + r"(?!\d)", s):
                return True
        return False
    return a.upper() in body.upper()


def _destination_unreachable(text: str, path: str, git_root: Optional[str]) -> Optional[str]:
    """Return the written destination if it cannot be reached, else None.

    A history pointer on a line that names a destination (``已删，权威入
    ui-12 R5``) makes a second claim. The file part must resolve like any
    pointer; an attached section / alias must exist inside that file; a bare
    section reference (``见 §8.x``) is checked against the scanned file itself.
    """
    m = DESTINATION_RE.search(text)
    if not m:
        return None
    dest = m.group("dest") or m.group("dest2")
    anchor = (m.group("anchor") or "") if m.group("dest") else ""
    if anchor and dest.endswith(".md"):
        dest = dest + " " + anchor
    # A bare section reference (``折叠入本文件 §3``) has no file part; check
    # it before splitting, or the split yields an empty file name.
    if dest.startswith("§"):
        return None if _anchor_in_file(path, dest) else dest
    file_part, sec_part = dest, ""
    # Anything after the ``.md`` is the anchor inside that file, however it is
    # written: ``X.md§3`` / ``X.md §3`` / ``X.md R5`` / ``X.md ui-12 R5``.
    m_file = re.match(r"^(?P<file>[\w./-]+\.(?:md|markdown))(?P<rest>.*)$", dest)
    if m_file:
        file_part = m_file.group("file")
        sec_part = m_file.group("rest").strip()
        if sec_part.startswith("§"):
            pass
        elif ALIAS_RE.match(sec_part) or re.match(r"^ui-\d{2}(?:-[\w-]+)?(?:\s+R\d{1,2})?$", sec_part):
            sec_part = "§" + sec_part  # route alias anchors through the same check
        else:
            sec_part = ""
    if file_part.endswith((".md", ".markdown")):
        status, detail = _resolve_pointer(file_part, path, git_root)
        if status in (RES_DANGLING,):
            return dest
        if status == RES_BARE:
            detail = detail.split("\n")[0] if detail else ""
        if sec_part and detail and not _anchor_in_file(detail, sec_part):
            return dest
        return None
    # ``ui-12 R5``: a short record id plus the section inside it. The record is
    # found by its stem anywhere under the roots; the section must be inside.
    m2 = re.match(r"^(?P<stem>ui-\d{2}(?:-[\w-]+)?)(?:\s+(?P<anchor>R\d{1,2}))?$", file_part)
    if m2:
        stem = m2.group("stem")
        anchor = m2.group("anchor") or ""
        for root in [r for r in [git_root, *EXTRA_REPO_ROOTS] if r]:
            for dp, _dn, fns in os.walk(root):
                if ".git" in dp.split(os.sep):
                    continue
                for fn in fns:
                    if fn.lower().endswith(".md") and os.path.splitext(fn)[0].startswith(stem):
                        if not anchor or _anchor_in_file(os.path.join(dp, fn), anchor):
                            return None
                        return dest
        return dest
    # bare section / alias: must exist in the scanned file (or any root for aliases)
    if file_part.startswith("§"):
        return None if _anchor_in_file(path, file_part) else dest
    if ALIAS_RE.match(file_part):
        roots = [r for r in [git_root, *EXTRA_REPO_ROOTS] if r]
        return None if _alias_in_headings(roots, file_part) else dest
    return None


def _classify_unresolved(target: str, text: str, path: str, git_root: Optional[str]) -> str:
    """Pick the label for a target that resolved to nothing on disk.

    History wording on the line turns absence into a claim: a git deletion
    record backs it ([历史指针], info), no record leaves it unverifiable
    ([历史指针·未入库], error). Without history wording it is simply dangling.
    """
    # A stated destination is the stronger claim: check it first, whatever the
    # verb. "已删除，权威入 ui-12 R5" is only as true as R5 is reachable.
    # The current target is masked out of the line first, or a live file that
    # merely sits beside the dead one (``X 已删，折叠入 Y``) would be taken as
    # the destination and vouch for the move.
    masked = text.replace(target, " ")
    if MOVED_POINTER_RE.search(text) and DESTINATION_RE.search(masked):
        return DESTINATION_LABEL if _destination_unreachable(masked, path, git_root) else HISTORICAL_POINTER_LABEL
    if HISTORICAL_POINTER_RE.search(text):
        return HISTORICAL_POINTER_LABEL if _has_deletion_record(git_root, target) else UNTRACKED_POINTER_LABEL
    return DANGLING_LABEL


def _dangling_targets(text: str, path: str, git_root: Optional[str]):
    """Yield ``(target, sec, label)`` for every doc pointer in *text* that is
    not a plain resolved file.

    URL, placeholder and generated-artifact pointers are skipped. A resolved
    pointer yields nothing. BARE / EXTERNAL / ALIAS / HISTORICAL yield their
    info-level label; UNTRACKED / DANGLING yield an error-level label.
    """
    for m in DOC_POINTER_RE.finditer(text):
        target = m.group("target")
        if target.startswith(("http://", "https://")):
            continue
        # A URL whose scheme was consumed by the regex prefix (``//host/x.md``)
        # is still a URL: the target starts with "/" or the char before it is "/".
        if target.startswith("/") or (m.start("target") > 0 and text[m.start("target") - 1] == "/"):
            continue
        if DANGLING_PLACEHOLDER_RE.match(target) or DANGLING_GENERATED_RE.match(target):
            continue
        # A glob (``docs/*.md``) names a family of files, not one file; there is
        # nothing to resolve and every member would have to be checked. The
        # regex drops a ``*/`` directory segment, so a glob remnant is also
        # detected by the character right before the target.
        if GLOB_TARGET_RE.search(target) or (
                m.start("target") > 0 and text[m.start("target") - 1] == "*") or (
                m.start("target") > 1 and text[m.start("target") - 2:m.start("target")] == "*."):
            continue
        # ``<报告基名>.landing-plan.md``: the regex starts at the dot after the
        # placeholder closes, so the target is the template tail, not a file.
        if m.start("target") > 0 and text[m.start("target") - 1] == ">":
            continue
        status, detail = _resolve_pointer(target, path, git_root)
        if status == RES_OK:
            # The file exists; a numeric section written after it must exist
            # inside it too. Only ``§<digits>`` is checked: a placeholder
            # (``§N.x``) is not a claim, and alias anchors in plain prose
            # are too ambiguous to verify mechanically.
            sec = (m.group("sec") or "").strip()
            if re.fullmatch(r"§\d+(?:\.\d+)*\.?", sec) and detail and not _anchor_in_file(detail, sec):
                yield target, sec, SECTION_LABEL
            continue
        # A heading that defines the number (``# Decision ADR-0007``) is the
        # record itself, not a pointer to it.
        if status == RES_ALIAS and text.lstrip().startswith("#"):
            continue
        if status == RES_BARE:
            matches = [d for d in (detail or "").split("\n") if d]
            n = len(matches)
            label = BARE_AMBIGUOUS_LABEL if n >= 2 else BARE_POINTER_LABEL
            # Show where the name actually lives so the fix (add the prefix) is
            # mechanical; ambiguity shows every candidate, uniqueness shows one.
            shown = " | ".join(os.path.relpath(x, git_root) if git_root and x.startswith(git_root) else x for x in matches[:3])
            yield target, (m.group("sec") or ""), f"{label} ({n} 处: {shown})"
            continue
        if status == RES_EXTERNAL:
            yield target, (m.group("sec") or ""), EXTERNAL_POINTER_LABEL
            continue
        if status == RES_ALIAS:
            yield target, (m.group("sec") or ""), ALIAS_POINTER_LABEL
            continue
        yield target, (m.group("sec") or ""), _classify_unresolved(target, text, path, git_root)

def _dangling_hits(path: str, targets) -> List[Hit]:
    """Flag doc pointers whose target file is missing from the scanned repo."""
    git_root = _git_root(path)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    exempt_lines = _dangling_section_lines(lines)
    hits: List[Hit] = []
    for line_no, text in targets:
        if not text or line_no in exempt_lines:
            continue
        seen: set = set()
        found = list(_dangling_targets(text, path, git_root))
        for target, sec, label in found:
            if (target, label) in seen:
                continue
            seen.add((target, label))
            hits.append(Hit(path=path, line_no=line_no,
                            pattern=f"{label} target={target}{sec}",
                            text=text.strip()[:200]))
        # A move claim with no file pointer (``折叠入本文件 §9``) never enters
        # the pointer loop above, so its destination would go unchecked. The
        # line is still a claim about where content went; check it on its own.
        if not found and MOVED_POINTER_RE.search(text):
            bad = _destination_unreachable(text, path, git_root)
            if bad:
                hits.append(Hit(path=path, line_no=line_no,
                                pattern=f"{DESTINATION_LABEL} target={bad}",
                                text=text.strip()[:200]))
    return hits


def _git_root(path: str) -> Optional[str]:
    """Return the git repository root containing *path*, or None."""
    p = path if os.path.isdir(path) else (os.path.dirname(path) or ".")
    root = os.path.abspath(p)
    while True:
        if os.path.isdir(os.path.join(root, ".git")):
            return root
        parent = os.path.dirname(root)
        if parent == root:
            return None
        root = parent


_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

# Newly-added comments with no narration marker still need human classification.
NEW_COMMENT_LABEL = "新增注释·待归类(按核心原则)"


def scan_diff(paths: List[str], base: str, exts: List[str]) -> List[Hit]:
    """Flag comment lines added by `git diff <base>` under *paths*.

    Necessity of a comment cannot be judged mechanically, so the gate is
    presence itself: every newly-added comment line becomes a candidate that
    must be classified against the core principle or removed. Lines matching a
    narration marker are labeled with that marker instead. Markdown body lines are
    content rather than comments, so only timeline / narration / date-annotation
    matches are flagged there.
    """
    import subprocess

    hits: List[Hit] = []
    for root in paths:
        repo = _git_root(root)
        if repo is None:
            print(f"（--diff 跳过 {root}：不在 git 仓库内）")
            continue
        spec = ["git", "-C", repo, "diff", "-U0", "--no-color", base, "--"]
        rel = os.path.relpath(os.path.abspath(root), repo)
        if rel != ".":
            spec.append(rel)
        try:
            proc = subprocess.run(spec, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"（--diff 跳过 {root}：git diff 失败 {exc}）")
            continue
        cur_path: Optional[str] = None
        new_ln = 0
        for line in proc.stdout.splitlines():
            if line.startswith("diff --git"):
                m = re.search(r" b/(.+)$", line)
                cur_path = m.group(1) if m else None
                new_ln = 0
            elif line.startswith("+++ "):
                m = re.match(r"\+\+\+ b/(.*)$", line)
                cur_path = m.group(1) if m else None
                new_ln = 0
            elif line.startswith("--- ") or line.startswith("index "):
                continue
            elif _HUNK_RE.match(line):
                # hunk start is the line number of the first "+" line; the "+"
                # branch below uses new_ln *before* incrementing, so seed it
                # one below to keep every reported line number exact.
                new_ln = int(_HUNK_RE.match(line).group(1)) - 1
            elif cur_path is not None and line.startswith("+"):
                new_ln += 1
                body = line[1:]
                ext = _ext_of(cur_path)
                if ext not in exts:
                    continue
                if ext in MD_EXTS:
                    dh = _dangling_line_hit(os.path.join(repo, cur_path), new_ln, body, repo)
                    if dh is not None:
                        hits.append(dh)
                    tl = _md_timeline_label(body)
                    if tl:
                        hits.append(Hit(path=os.path.join(repo, cur_path),
                                        line_no=new_ln, pattern=tl,
                                        text=body.strip()))
                    else:
                        matched = next((p for p in MARKERS if p.search(body)), None)
                        if matched:
                            hits.append(Hit(path=os.path.join(repo, cur_path),
                                            line_no=new_ln, pattern=matched.pattern,
                                            text=body.strip()))
                        elif _has_date_outside_filename(body):
                            hits.append(Hit(path=os.path.join(repo, cur_path),
                                            line_no=new_ln, pattern=DATE_NOTE_LABEL,
                                            text=body.strip()))
                    continue
                if ext in HTML_LIKE:
                    parts = [mm.group(1) for mm in re.finditer(r"<!--(.*?)-->", body)]
                    ct = _comment_text(body, "ts")
                    if ct:
                        parts.append(ct)
                    ct = "\n".join(p.strip() for p in parts if p.strip())
                else:
                    ct = _comment_text(body, ext)
                if not ct:
                    continue
                matched = next((p for p in MARKERS if p.search(ct)), None)
                if matched is None and ext in CONFIG_EXTS:
                    cvm = next((p for p in CONFIG_VERBOSE_MARKERS if p.search(ct)), None)
                    if cvm is not None:
                        hits.append(Hit(path=os.path.join(repo, cur_path), line_no=new_ln,
                                        pattern="[配置冗余]" + cvm.pattern, text=ct.strip()))
                        continue
                if matched is None:
                    review = next((lbl for lbl, p in PRINCIPLE_MARKERS if p.search(ct)), None)
                    label = "[待归类]" + review if review else NEW_COMMENT_LABEL
                else:
                    label = matched.pattern
                hits.append(Hit(path=os.path.join(repo, cur_path), line_no=new_ln,
                                pattern=label, text=ct.strip()))
                dh = _dangling_line_hit(os.path.join(repo, cur_path), new_ln, ct, repo)
                if dh is not None:
                    hits.append(dh)
            # "-" (deleted) and " " (context) lines never advance new_ln
    return hits


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="+", help="files or directories to scan")
    parser.add_argument("--ext", default=",".join(DEFAULT_EXTS),
                        help="comma-separated extensions to scan (default: common source exts)")
    parser.add_argument("--diff", nargs="?", const="HEAD", default=None, metavar="BASE",
                        help="scan only lines added by `git diff BASE` (default BASE=HEAD) "
                             "under the given paths, instead of whole files")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--external-map", action="append", default=[], metavar="NAME=DIR",
                        help="named external location a pointer path may start with "
                             "(repeatable), e.g. governance=../sibling/governance; matched "
                             "pointers are reported as cross-repo, not dangling")
    parser.add_argument("--repo-root", action="append", default=[], metavar="DIR",
                        help="additional repository root to resolve doc pointers against "
                             "(repeatable). Use for sibling repos, e.g. the docs repo when "
                             "scanning a code repo, so cross-repo pointers are not misreported.")
    args = parser.parse_args(argv)
    EXTRA_REPO_ROOTS[:] = [os.path.abspath(r) for r in args.repo_root if r.strip()]
    EXTERNAL_MAP.clear()
    for item in args.external_map:
        name, sep, d = item.partition("=")
        if sep and name.strip() and d.strip():
            EXTERNAL_MAP[name.strip()] = os.path.abspath(d.strip())

    exts = [e.strip().lower().lstrip(".") for e in args.ext.split(",") if e.strip()]
    all_hits: List[Hit] = []

    if args.diff is not None:
        all_hits.extend(scan_diff(args.paths, args.diff, exts))
    else:
        for root in args.paths:
            for path in collect_paths(root, exts):
                ext = _ext_of(path)
                all_hits.extend(scan_file(path, ext))

    if args.json:
        payload = [{"path": h.path, "line": h.line_no,
                    "pattern": h.pattern, "text": h.text,
                    "level": "info" if _is_info(h.pattern) else "error"} for h in all_hits]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if not all_hits:
            print("✓ 未发现变更叙述类注释候选。")
        else:
            n_err = sum(1 for h in all_hits if not _is_info(h.pattern))
            n_info = len(all_hits) - n_err
            print(f"发现 {n_err} 处候选 + {n_info} 处指针性质提示（需人工复核，脚本不自动修改）：\n")
            for h in all_hits:
                kind = "提示" if _is_info(h.pattern) else "命中"
                print(f"{h.path}:{h.line_no} | {kind}[{h.pattern}]")
                print(f"    {h.text}\n")

    return 1 if all_hits else 0


if __name__ == "__main__":
    sys.exit(main())
