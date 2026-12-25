#!/usr/bin/env python3
"""Check that the rules stated in several documents stay in sync.

The same handful of rules is written down in more than one place: the
skill overview, the detailed triage reference, and the copy-paste prompts.
That is deliberate — the prompts have to stand on their own so they still
work when pasted into a chat — but it means a change made in one file can
silently go missing in the others. The result is two documents that
disagree about, say, how many retries are allowed.

This script checks the rules that must not drift: the retry limit,
the four authorization-boundary categories, the assertion rules (including
the acceptance-level rule), and the triage-mode / gap-dimension entries
that an edit can silently drop. It also flags superseded wordings (FORBIDDEN) whose presence would silently reintroduce a fixed
rule conflict. Rules marked `unique` additionally fail when their
wording is duplicated inside a single document. It only *reports* — it
never edits the documents.

Usage:
    python check_rule_consistency.py [skill-dir] [--json]

The skill directory defaults to the parent of this script's directory.

Exit code is 0 when every rule is consistent, 1 when at least one drifts.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

# The documents that state the rules, in the order they are reported.
DOCS: Tuple[str, ...] = (
    "SKILL.md",
    "references/failure-triage.md",
    "references/prompt-templates.md",
)

# Documents that are allowed not to state a given rule. The prompt
# templates are self-contained by design, so they state every rule; the
# triage reference is the detailed home of the failure-handling rules.
OPTIONAL: Dict[str, Tuple[str, ...]] = {}


@dataclass
class Rule:
    """One rule that must read the same everywhere it appears.

    `pattern` extracts the parameter from a document; the values found in
    different documents have to agree. A rule without a capture group is
    compared by the matched text itself, so two different wordings of the
    same rule count as a drift — the point is to keep one wording.
    """
    name: str
    pattern: str                 # regex, optionally with one capture group
    docs: Tuple[str, ...] = DOCS  # documents that must state it
    note: str = ""
    unique: bool = False           # also fail when duplicated in one document


# RULES: parameter-bearing and wording rules that must read the same in every document.
RULES: List[Rule] = [
    Rule(
        name="重试上限",
        pattern=r"重试\s*(\d+)\s*次",
        note="超过上限后必须停下汇报，而不是继续重试",
    ),
    Rule(
        name="授权边界类别",
        pattern=r"(共享库\s*/\s*生产库|生产库\s*/\s*共享库)",
        note="四类越界操作的首类；其余三类按同一清单核对",
    ),
    Rule(
        name="禁止放宽断言",
        pattern=r"(不得为(?:让用例通过|通过用例)而?放宽断言)",
        note="放宽断言必须先经人工确认；措辞也要统一，否则读者会当成两条规则",
    ),
    Rule(
        name="B类信息禁止假设",
        pattern=r"不允许假设，只能问人",
        docs=("SKILL.md", "references/failure-triage.md"),
        note="凭证、授权范围、期望值来源、完成定义只能由人提供；"
             "prompt-templates 的提问提示词里不出现该句属预期",
    ),
    Rule(
        name="B类阻塞处理",
        pattern=r"阻塞的 B 类，解决前不得动手；非阻塞的 B 类，可先做不依赖它的部分，同时等回复",
        docs=("SKILL.md", "references/prompt-templates.md", "templates/gap-analysis.md"),
        note="B 类统一处理口径，判定依据是每题的「阻塞：是/否」，不用另加字段",
    ),
    Rule(
        name="D类默认假设口径",
        pattern=r"不算待确认项，不阻塞",
        docs=("SKILL.md", "references/prompt-templates.md", "templates/gap-analysis.md",
              "templates/execution-plan.md"),
        note="D 类默认假设写入「已采用的默认假设」，交付时汇总；不得混入待确认项，"
             "否则会误触 Phase 2「待确认项非空必须停下」的停止条件",
    ),
    Rule(
        name="九对账清单",
        pattern=r"断言[、+\s]*代码模式[、+\s]*资源池姿态[、+\s]*TODO\s*/\s*占位符清零[、+\s]*写死值清零[、+\s]*门控改动标注[、+\s]*不可逆操作护栏作账[、+\s]*依赖声明对账[、+\s]*质量门对账",
        docs=("SKILL.md", "templates/execution-plan.md", "references/prompt-templates.md",
              "references/reconciliation.md"),
        note="完成判据对账为九项（九对账）：断言、代码模式、资源池姿态、TODO / 占位符清零、写死值清零、门控改动标注、"
             "不可逆操作护栏作账、依赖声明对账、质量门对账；枚举顺序与措辞三处必须一致，漏一项就回到只看退出码的老路",
    ),
    Rule(
        name="静态门四件枚举",
        pattern=r"收集用例[、，][^。\n]{0,40}编译[^。\n]{0,40}变量引用核对[^。\n]{0,40}登录态前置检查",
        docs=("SKILL.md", "references/failure-triage.md", "references/prompt-templates.md"),
        note="不可逆操作静态门的四件枚举，顺序与措辞三处必须一致；"
             "完整核对表在 failure-triage.md，SKILL.md 与提示词为枚举引用",
    ),
    Rule(
        name="骨架示意不得照抄",
        pattern=r"方案示意[，、\s]*不得直接照抄",
        docs=("SKILL.md", "templates/execution-plan.md", "references/prompt-templates.md"),
        note="骨架代码只能当方案示意，实现以现有代码的真实写法为准；"
             "照抄骨架等于把推断当事实",
    ),
    Rule(
        name="缺口分析独立成文件",
        pattern=r"独立成文件[^。]*不得合并",
        docs=("SKILL.md", "templates/gap-analysis.md"),
        note="gap-analysis.md 必须独立成文件，不得合并进其它设计文档；"
             "缺口分析有自己的生命周期（回填台账、事后确认）",
    ),
    Rule(
        name="验收层次不得降档",
        pattern=r"不得把验收从「结果是否正确」降到「关键字出现过 / 命令跑过 / 退出码为 0」",
        note="与铁律·断言强度守恒同源：把验收降到关键字/退出码在 dry-run 下不产生失败信号；"
             "三份文档须逐字一致，缺一份或改写措辞都算漂移",
        unique=True,
    ),
    Rule(
        name="定档组合优先级",
        pattern=r"定档组合优先级",
        docs=("SKILL.md",),
        note="轻量档与环境不可用同时成立时的优先级口径；删掉该段会退回「只写注记、不构造替代探针」",
        unique=True,
    ),
    Rule(
        name="缺口维度：条件分支覆盖与产出物验收",
        pattern=r"\| 条件分支覆盖 \|[^\n]*\n\| 产出物验收 \|",
        docs=("templates/gap-analysis.md",),
        note="§2 这两个维度须相邻保留；任一被删、改名或调序都会使匹配消失并被报为未声明",
        unique=True,
    ),
    Rule(
        name="B/D类双向正反论证",
        pattern=r"B/D 类裁决可配双向正反论证（对每个拟做/不做的项构造最强正反方），裁决记录随缺口表交付",
        docs=("SKILL.md", "templates/gap-analysis.md", "references/prompt-templates.md"),
        note="B/D 类裁决可按需加装双向正反论证，裁决记录随 gap-analysis.md 一并交付；"
             "三处措辞逐字一致，漏一处就等于该能力没有交付入口",
        unique=True,
    ),
    Rule(
        name="护栏拒绝先于失败归因",
        pattern=r"护栏 / 权限拒绝先于失败归因",
        docs=("SKILL.md", "references/failure-triage.md"),
        note="护栏 / 权限拒绝是策略信号不是失败信号，不得进入常规失败归因、"
             "不得重试原命令或无差别等效绕过；两处措辞保持一致",
    ),
    Rule(
        name="失败信号可信性先于失败归因",
        pattern=r"失败信号可信性先于失败归因（通道归因）",
        docs=("SKILL.md", "references/failure-triage.md"),
        note="执行通道是比校验器更上游的乘数项；矛盾失败信号第一时刻换通道，"
             "不等重试计数耗尽",
    ),
    Rule(
        name="判定信号完整性",
        pattern=r"gate / 判定链上的命令\*\*禁止尾接展示管道\*\*",
        docs=("SKILL.md", "references/failure-triage.md"),
        note="无 pipefail 时管道退出码 = 最后一元素退出码；判定与展示分离",
    ),
    Rule(
        name="空信号仪器校准探针",
        pattern=r"先用一个\*\*已知必然发生的同类操作\*\*做仪器校准探针",
        docs=("SKILL.md", "references/failure-triage.md"),
        note="验证工具产出空 / 无信号结果时先校准仪器再归因；"
             "无读数换等价观测手段，不按代码失败排查",
    ),
    Rule(
        name="加载自检",
        pattern=r"协议未完整加载",
        docs=("SKILL.md",),
        note="加载自检（第一动作）防截断：被截断必须先 Read 全文否则停止执行；"
             "删掉自检 = 回到「开着环跑协议自身」",
        unique=True,
    ),
    Rule(
        name="失败归因先定层",
        pattern=r"失败归因先定层，再分类",
        docs=("SKILL.md", "references/failure-triage.md"),
        note="运行时失败先判用法 / 环境配置 / 被测系统三层再进三类归因；"
             "删掉定层 = 回到「工具箱决定归因」，环境配置问题被当代码缺陷修",
    ),
    Rule(
        name="提交自查表外置",
        pattern=r"references/submission-checklist\.md",
        docs=("SKILL.md",),
        note="完整自查表（46 项）外置为引用文件，SKILL.md 只保留核心十一项；"
             "删除指针会让完整清单静默失效",
    ),
    Rule(
        name="铁律标题",
        pattern=r"## 铁律\n",
        docs=("SKILL.md",),
        note="铁律标题去计数化，交叉引用按名称锚点（铁律·断言强度守恒 / 铁律·方案确认门等）；"
             "出现「五条 / 六条铁律」计数标题即被 FORBIDDEN 拦截",
        unique=True,
    ),
]

# Wordings that must not appear anywhere. Each is a superseded phrasing
# that would silently reintroduce a resolved conflict — unlike the rules
# above, the check flags the *presence* of the text, not disagreement.
# Matching is exact by design: a rewording of a superseded phrase slips
# through, so append the new wording here when it reappears in testing.
FORBIDDEN: List[Tuple[str, str]] = [
    ("AI 不确定或做了假设",
     "旧措辞会把「做了假设」的地方塞回待确认项，触发「待确认项非空必须停」。"
     "正确口径：待确认项只收「AI 无法判断的地方」，默认假设放 §4b"),
    ("四对账",
     "对账清单为九项（九对账）；出现「四对账」说明该处未与 reconciliation.md 同步"),
    ("六对账",
     "对账清单为九项（九对账）；出现「六对账」说明该处未与 reconciliation.md 同步"),
    ("八对账",
     "对账清单为九项（九对账）；出现「八对账」说明该处未与 reconciliation.md 同步"),
    ("TODO 清零",
     "对账第 4 项为「TODO / 占位符清零」；出现「TODO 清零」旧名说明该处未同步"),
    ("五条铁律",
     "铁律标题不带计数、交叉引用按名称锚点；出现计数标题说明该处未同步"),
]

# Quoted in SKILL.md, references/code-discipline.md §8, references/reconciliation.md and README.md; move a category = update every quoted count.
EXPECTED_SMELL_GROUPS: Dict[str, int] = {"A": 3, "B": 2, "C": 20, "D": 3}
SMELL_TOTAL = sum(EXPECTED_SMELL_GROUPS.values())


@dataclass
class Finding:
    rule: str
    severity: str      # 高 / 中
    detail: str
    evidence: List[str]


def read_doc(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def collect_values(text: str, rule: Rule) -> List[str]:
    """All values the rule takes in one document.

    A rule without a capture group is compared by the matched wording, so
    two different phrasings inside one document count as a drift — the
    check exists to keep one wording, not to accept synonyms.
    """
    out: List[str] = []
    for m in re.finditer(rule.pattern, text):
        raw = m.group(1) if m.groups() else m.group(0)
        value = " ".join(raw.split())
        if value not in out:
            out.append(value)
    return out


def check_smell_structure(text: str) -> List[Finding]:
    """Check grouping and numbering of the code-smell checklist.

    text: contents of references/code-smells.md. Returns findings for a
    missing / duplicated / out-of-range id, a category outside every group or
    without a judgement or remedy bullet, and a group count differing from
    EXPECTED_SMELL_GROUPS.
    """
    findings: List[Finding] = []
    group_re = re.compile(r"^## [一二三四五六七八九十]+、([A-Z]) 组[：:]")
    cat_re = re.compile(r"^### (\d+)\s")
    section_re = re.compile(r"^## ")

    counts: Dict[str, int] = {}
    ids: List[int] = []
    per_cat: Dict[int, List[int]] = {}   # id -> [judgement bullets, remedy bullets]
    current_group: Optional[str] = None
    current_id: Optional[int] = None
    seen_groups: List[str] = []

    for line in text.split("\n"):
        m = group_re.match(line)
        if m:
            current_group = m.group(1)
            seen_groups.append(current_group)
            counts.setdefault(current_group, 0)
            current_id = None
            continue
        if section_re.match(line):
            # Any other level-2 heading ends the current group.
            current_group = None
            current_id = None
            continue
        m = cat_re.match(line)
        if m:
            current_id = int(m.group(1))
            ids.append(current_id)
            per_cat[current_id] = [0, 0]
            if current_group is None:
                findings.append(Finding(
                    rule="坏味道清单结构",
                    severity="高",
                    detail=f"第 {current_id} 类出现在任何分组标题之外",
                    evidence=[line.strip()],
                ))
            else:
                counts[current_group] += 1
            continue
        if current_id is not None:
            if line.lstrip().startswith("- **判定**"):
                per_cat[current_id][0] += 1
            elif line.lstrip().startswith("- **处理**"):
                per_cat[current_id][1] += 1

    expected = set(range(1, SMELL_TOTAL + 1))
    found = set(ids)
    missing = sorted(expected - found)
    duplicated = sorted({i for i in ids if ids.count(i) > 1})
    if missing:
        findings.append(Finding(
            rule="坏味道清单结构",
            severity="高",
            detail=f"编号缺失：{missing}（应为 1..{SMELL_TOTAL} 连续）",
            evidence=[],
        ))
    if duplicated:
        findings.append(Finding(
            rule="坏味道清单结构",
            severity="高",
            detail=f"编号重复：{duplicated}",
            evidence=[],
        ))
    unexpected = sorted(found - expected)
    if unexpected:
        findings.append(Finding(
            rule="坏味道清单结构",
            severity="高",
            detail=f"编号越界：{unexpected}（清单固定 {SMELL_TOTAL} 类）",
            evidence=[],
        ))

    for i, (j, h) in sorted(per_cat.items()):
        if j == 0 or h == 0:
            findings.append(Finding(
                rule="坏味道清单结构",
                severity="中",
                detail=f"第 {i} 类缺少要点：判定 {j} 条、处理 {h} 条（各应有 1 条）",
                evidence=[],
            ))

    summary = "、".join(f"{g}={counts.get(g, 0)}" for g in "ABCD")
    total = sum(counts.values())
    if total != SMELL_TOTAL or sorted(counts) != list("ABCD"):
        findings.append(Finding(
            rule="坏味道清单结构",
            severity="高",
            detail=f"分组计数异常：{summary}，合计 {total}（应 A+B+C+D={SMELL_TOTAL} 且四组齐全）"
                   "——其它文档引用的分组数字须与此一致",
            evidence=[],
        ))
    elif any(counts[g] != EXPECTED_SMELL_GROUPS[g] for g in "ABCD"):
        # Total still adds up but a category moved between groups.
        expected = "、".join(f"{g}={EXPECTED_SMELL_GROUPS[g]}" for g in "ABCD")
        findings.append(Finding(
            rule="坏味道清单结构",
            severity="高",
            detail=f"分组计数与登记值不符：实际 {summary}，登记 {expected}"
                   "——类别移组须同步更新其它文档引用的分组数字与本脚本的 EXPECTED_SMELL_GROUPS",
            evidence=[],
        ))
    return findings


def check_checklist_count(skill_dir: str) -> List[Finding]:
    """The item count SKILL.md quotes must match the real checklist.

    submission-checklist.md states its total in three places (title, the
    group table's sum line, the closing count note). SKILL.md quotes that
    total twice. A generic Rule cannot express "these numbers must agree"
    because the wording around the number varies, so this function collects
    every `N 项` that sits next to a checklist word and compares the sets.
    """
    findings: List[Finding] = []
    docs = ("SKILL.md", "references/submission-checklist.md")
    texts = {d: read_doc(os.path.join(skill_dir, d)) for d in docs}
    if not all(texts.values()):
        return findings

    # A number that is followed by 项 and preceded (within ~12 chars) by a
    # checklist word, or the "= N。" closing a 项数合计 sum line (that line
    # has no 项 after the number). Two groups keep the alternation from
    # swallowing the number into a non-capturing branch.
    near = re.compile(
        r"(?:自查表|完整清单|项数合计|共)[^。\n]{0,12}?(\d+) 项"
        r"|项数合计[^。\n]*?=\s*(\d+)。"
        r"|(\d+) 项(?:完整清单|，按)"
    )
    per_doc: Dict[str, List[str]] = {}
    for d, text in texts.items():
        vals: List[str] = []
        for m in near.finditer(text):
            v = m.group(1) or m.group(2) or m.group(3)
            if v and v not in vals:
                vals.append(v)
        per_doc[d] = vals
        if len(vals) > 1:
            findings.append(Finding(
                rule="自查表项数",
                severity="高",
                detail=f"`{d}` 内部引用的自查表项数不一致：" + "、".join(vals),
                evidence=[],
            ))

    skill_vals = set(per_doc["SKILL.md"])
    checklist_vals = set(per_doc["references/submission-checklist.md"])
    if skill_vals and checklist_vals and skill_vals != checklist_vals:
        findings.append(Finding(
            rule="自查表项数",
            severity="高",
            detail=("SKILL.md 引用的自查表项数与 submission-checklist.md 不一致："
                    f"SKILL.md={'/'.join(sorted(skill_vals))}，"
                    f"submission-checklist.md={'/'.join(sorted(checklist_vals))}"
                    "——增删自查表条目时两处同步"),
            evidence=[],
        ))
    return findings


def check(skill_dir: str) -> List[Finding]:
    findings: List[Finding] = []

    # Collect every document any rule references — a rule may be pinned to
    # a template file that is not part of the default DOCS set.
    all_docs: List[str] = []
    for d in DOCS:
        if d not in all_docs:
            all_docs.append(d)
    for rule in RULES:
        for d in rule.docs:
            if d not in all_docs:
                all_docs.append(d)
    texts = {d: read_doc(os.path.join(skill_dir, d)) for d in all_docs}

    # Superseded wordings must not survive anywhere in the rule documents.
    for d, text in texts.items():
        if not text:
            continue
        for phrase, why in FORBIDDEN:
            if phrase in text:
                findings.append(Finding(
                    rule="禁用语",
                    severity="高",
                    detail=f"`{d}` 出现已被取代的措辞「{phrase}」：{why}",
                    evidence=[],
                ))

    missing_docs = [d for d, t in texts.items() if not t]
    for d in missing_docs:
        findings.append(Finding(
            rule="文档存在性",
            severity="高",
            detail=f"规则文档缺失，无法核对一致性：{d}",
            evidence=[],
        ))

    # Generic duplicate-paragraph detection. The `unique` flag above only
    # covers patterns registered in RULES; a whole paragraph pasted twice
    # (a double-applied patch) matches no rule, so it is checked here for
    # every document. Threshold is long enough that short structural lines
    # (table separators, list bullets) never trip it.
    DUP_LINE_MIN_CHARS = 80
    for d, text in texts.items():
        if not text:
            continue
        seen: Dict[str, int] = {}
        for lineno, line in enumerate(text.split("\n"), start=1):
            s = line.strip()
            if len(s) < DUP_LINE_MIN_CHARS:
                continue
            seen.setdefault(s, []).append(lineno)
        for s, linenos in sorted(seen.items(), key=lambda kv: kv[1][0]):
            if len(linenos) > 1:
                findings.append(Finding(
                    rule="重复段",
                    severity="中",
                    detail=(f"`{d}` 第 {'、'.join(str(n) for n in linenos)} 行内容完全相同"
                            f"（{len(s)} 字符），可能是补丁被重复应用"),
                    evidence=[s[:80] + ("…" if len(s) > 80 else "")],
                ))

    # Wording rules cannot see whether the categories still add up per group.
    smells_path = os.path.join(skill_dir, "references/code-smells.md")
    smells_text = read_doc(smells_path)
    if smells_text:
        findings.extend(check_smell_structure(smells_text))

    findings.extend(check_checklist_count(skill_dir))

    for rule in RULES:
        per_doc = {d: collect_values(texts[d], rule) for d in rule.docs}

        # Unique is opt-in: most rules may legitimately be quoted more than once.
        if rule.unique:
            for d in rule.docs:
                if d in missing_docs:
                    continue
                hits = sum(1 for _ in re.finditer(rule.pattern, texts[d]))
                if hits > 1:
                    findings.append(Finding(
                        rule=rule.name,
                        severity="中",
                        detail=f"`{d}` 中「{rule.name}」出现 {hits} 次"
                               "（unique 规则要求最多 1 次），可能是措辞被重复插入",
                        evidence=[],
                    ))

        # A document that does not state the rule at all.
        for d in rule.docs:
            if d in missing_docs:
                continue
            if not per_doc[d]:
                findings.append(Finding(
                    rule=rule.name,
                    severity="中",
                    detail=f"`{d}` 未声明「{rule.name}」，与其它文档可能不一致"
                          + (f"（{rule.note}）" if rule.note else ""),
                    evidence=[],
                ))

        # The same document stating the rule with different values — a
        # self-contradiction, which is easy to introduce and hard to spot.
        for d, vals in per_doc.items():
            if len(vals) > 1:
                findings.append(Finding(
                    rule=rule.name,
                    severity="高",
                    detail=f"`{d}` 内部对「{rule.name}」给出了不同取值："
                           + "、".join(repr(v) for v in vals),
                    evidence=[],
                ))

        # The same rule stated with different values across documents.
        distinct = {}
        for d, vals in per_doc.items():
            for v in vals:
                distinct.setdefault(v, []).append(d)
        if len(distinct) > 1:
            detail = f"「{rule.name}」在不同文档中取值不一致：" + "；".join(
                f"{' / '.join(v)} → {k!r}" for k, v in sorted(distinct.items()))
            findings.append(Finding(
                rule=rule.name,
                severity="高",
                detail=detail,
                evidence=[f"{d}: {per_doc[d]}" for d in rule.docs if per_doc[d]],
            ))

    return findings


def main(argv: Optional[List[str]] = None) -> int:
    default_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("skill_dir", nargs="?", default=default_dir,
                        help="skill directory holding the rule documents")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    args = parser.parse_args(argv)

    findings = check(args.skill_dir)

    if args.json:
        print(json.dumps([{
            "rule": f.rule, "severity": f.severity,
            "detail": f.detail, "evidence": f.evidence,
        } for f in findings], ensure_ascii=False, indent=2))
        return 1 if findings else 0

    if not findings:
        print(f"✓ {len(RULES)} 条规则在所涉文档中一致；坏味道清单分组与编号结构校验通过；"
              f"自查表项数跨文件一致。")
        return 0

    order = {"高": 0, "中": 1}
    findings.sort(key=lambda f: (order.get(f.severity, 2), f.rule))
    print(f"发现 {len(findings)} 处规则不一致（需人工核对，脚本不自动修改）：\n")
    for f in findings:
        print(f"[{f.severity}] {f.rule}")
        print(f"    {f.detail}")
        for e in f.evidence:
            print(f"    - {e}")
        print()
    return 1


if __name__ == "__main__":
    sys.exit(main())
