#!/usr/bin/env python3
"""Check a step-level test-case CSV (one row per step).

Usage: python check_cases.py cases.csv
Exit code 0 = no ERROR (WARN allowed), 1 = at least one ERROR.
"""
import csv
import sys
from collections import Counter, OrderedDict

REQUIRED = ["用例编号", "场景", "用例名称", "前置条件", "优先级", "步骤号", "操作类型",
            "操作内容", "预期结果", "AI实操结果", "实际现象", "验收结果", "截图要点", "截图"]
HEAD_FIELDS = ["场景", "用例名称", "前置条件", "优先级"]
OP_TYPES = {"界面", "命令", "检查"}
AI_RESULTS = {"通过", "未通过", "与预期不一致", "未执行"}
ACCEPT = {"", "通过", "不通过", "阻塞"}
PRIO = {"P0", "P1", "P2", "P3"}
VAGUE = ("正常显示", "显示正常", "操作成功", "成功即可", "无异常", "正常")


def main(path):
    errors, warns = [], []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
        if missing:
            print(f"ERROR: 缺少列: {', '.join(missing)}")
            return 1
        rows = list(reader)

    cases = OrderedDict()
    for line, r in enumerate(rows, start=2):
        cid = (r["用例编号"] or "").strip()
        if not cid:
            errors.append(f"第{line}行: 用例编号为空")
            continue
        cases.setdefault(cid, []).append((line, r))

    step_counter = Counter()
    ai_counter = Counter()
    not_ready = []

    for cid, steps in cases.items():
        # step numbering
        nums = []
        for line, r in steps:
            try:
                nums.append(int(r["步骤号"].strip()))
            except ValueError:
                errors.append(f"{cid} 第{line}行: 步骤号不是数字")
        if nums and nums != list(range(1, len(nums) + 1)):
            errors.append(f"{cid}: 步骤号应从 1 连续编号，当前为 {nums}")

        # header fields on first step row
        first = steps[0][1]
        for col in HEAD_FIELDS:
            if not (first[col] or "").strip():
                errors.append(f"{cid}: 第 1 步行的「{col}」为空（前置条件没有请写「无」）")
        if first["优先级"].strip() and first["优先级"].strip() not in PRIO:
            errors.append(f"{cid}: 优先级非法 {first['优先级']}")

        case_ok = True
        for line, r in steps:
            tag = f"{cid} 第{line}行"
            if r["操作类型"].strip() not in OP_TYPES:
                errors.append(f"{tag}: 操作类型须为 界面/命令/检查")
            for col in ("操作内容", "预期结果", "截图要点"):
                if not (r[col] or "").strip():
                    errors.append(f"{tag}: 「{col}」为空")
            ai = r["AI实操结果"].strip()
            if ai not in AI_RESULTS:
                errors.append(f"{tag}: AI实操结果须为 {'/'.join(sorted(AI_RESULTS))}")
            if r["验收结果"].strip() not in ACCEPT:
                errors.append(f"{tag}: 验收结果须为空或 通过/不通过/阻塞")
            if ai in ("未通过", "与预期不一致") and not (r["实际现象"] or "").strip():
                errors.append(f"{tag}: AI实操结果为「{ai}」时必须填写实际现象")
            if ai == "通过" and not (r["实际现象"] or "").strip():
                warns.append(f"{tag}: AI实操结果为「通过」但实际现象为空，请补一句真实现象")
            for w in VAGUE:
                if w in r["预期结果"]:
                    warns.append(f"{tag}: 预期结果含模糊词「{w}」，请改成具体现象")
                    break
            if (r["截图"] or "").strip() and not (r["验收结果"] or "").strip():
                warns.append(f"{tag}: 已有截图但验收结果为空")
            step_counter["steps"] += 1
            ai_counter[ai] += 1
            if ai != "通过":
                case_ok = False
        if not case_ok:
            not_ready.append(cid)

    print(f"共 {len(cases)} 条用例，{step_counter['steps']} 个步骤")
    print("AI实操结果: " + " ".join(f"{k}:{v}" for k, v in sorted(ai_counter.items())))
    if not_ready:
        print("未全部实操通过的用例: " + ", ".join(not_ready))
    for w in warns:
        print("WARN :", w)
    for e in errors:
        print("ERROR:", e)
    print(f"结果: {len(errors)} 个 ERROR, {len(warns)} 个 WARN")
    return 1 if errors else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
