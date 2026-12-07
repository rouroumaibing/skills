#!/usr/bin/env python3
"""Generate input test values for one field.

Usage:
  python gen_values.py --type string --min 1 --max 50 [--format email|phone|url|date]
  python gen_values.py --type integer --min 1 --max 100
  Options: --no-probes  skip injection/XSS probe strings
           --csv        CSV output (values JSON-escaped) instead of JSON

Each value has:  类别, 值, 期望倾向, 说明
期望倾向:
  应接受   - valid by the stated constraints
  应拒绝   - violates the stated constraints
  规则决定 - accept or reject both fine IF the field rules say so, but the
             implicit criteria always apply: no 5xx, no stack trace, no
             executed/unescaped echo, no silent truncation or data loss

Boundaries assume the constraints you pass in are CORRECT. If they came from
code or a code-generated API doc, mark the expectation "待确认" until a
human confirms the intended rule.

Probe strings are the common, benign QA/pentest strings (alert(1), 7*7).
Use them only against test environments you are authorised to test.
"""
import argparse
import csv
import json
import sys

OVERLONG_CAP = 100_000


def S(cat, val, expect, note=""):
    return {"类别": cat, "值": val, "期望倾向": expect, "说明": note}


def string_boundaries(lo, hi):
    out = []
    if lo is None or lo == 0:
        out.append(S("边界长度", "", "规则决定", "空串（是否必填由规则决定）"))
    if lo is not None and lo > 0:
        out.append(S("边界长度", "", "应拒绝", "空串，低于最小长度"))
        if lo > 1:
            out.append(S("边界长度", "a" * (lo - 1), "应拒绝", f"长度={lo-1}（最小-1）"))
        out.append(S("边界长度", "a" * lo, "应接受", f"长度={lo}（最小）"))
        out.append(S("边界长度", "a" * (lo + 1), "应接受", f"长度={lo+1}（最小+1）"))
    if hi is not None:
        if hi >= 2:
            out.append(S("边界长度", "a" * (hi - 1), "应接受", f"长度={hi-1}（最大-1）"))
        out.append(S("边界长度", "a" * hi, "应接受", f"长度={hi}（最大）"))
        out.append(S("边界长度", "a" * (hi + 1), "应拒绝", f"长度={hi+1}（最大+1）"))
        over = min(hi * 20, OVERLONG_CAP)
        out.append(S("超长", "a" * over, "应拒绝", f"长度={over}，不得 5xx/超时/截断后静默保存"))
        # character vs byte vs code-point counting at the limit
        out.append(S("计数口径", "中" * hi, "应接受", f"{hi}个汉字（按字符计应接受；按字节计会超限）"))
        out.append(S("计数口径", "😀" * hi, "应接受", f"{hi}个emoji（4字节UTF-8/代理对，检查按字符/码点/字节的口径）"))
        out.append(S("计数口径", "😀" * (hi + 1), "应拒绝", f"{hi+1}个emoji"))
    else:
        out.append(S("超长", "a" * 10_000, "规则决定", "1万字符，未声明最大长度时检查是否有保护"))
    return out


def string_general():
    return [
        S("空白", " ", "规则决定", "单个空格"),
        S("空白", "   ", "规则决定", "纯空格（必填字段应视为空）"),
        S("空白", " a ", "规则决定", "首尾空格（是否trim，前后端是否一致）"),
        S("空白", "a\tb", "规则决定", "制表符"),
        S("空白", "a\nb", "规则决定", "换行（单行输入框粘贴多行）"),
        S("空白", "a\u3000b", "规则决定", "全角空格"),
        S("Unicode", "中文测试", "规则决定", "中文"),
        S("Unicode", "😀", "规则决定", "emoji（4字节，检查数据库是否 utf8mb4）"),
        S("Unicode", "👨\u200d👩\u200d👧", "规则决定", "ZWJ 组合emoji（视觉1个，码点5个）"),
        S("Unicode", "e\u0301", "规则决定", "组合字符（视觉1个，码点2个；规范化问题）"),
        S("Unicode", "Ａｂｃ１２３", "规则决定", "全角字母数字"),
        S("Unicode", "a\u200bb", "规则决定", "零宽空格（肉眼不可见，影响唯一性/匹配）"),
        S("Unicode", "\u202etxt.exe", "规则决定", "RTL 覆盖字符（显示欺骗）"),
        S("Unicode", "مرحبا", "规则决定", "从右到左文字"),
        S("特殊字符", "a'b", "规则决定", "单引号"),
        S("特殊字符", 'a"b', "规则决定", "双引号"),
        S("特殊字符", "a\\b", "规则决定", "反斜杠"),
        S("特殊字符", "a`b", "规则决定", "反引号"),
        S("特殊字符", "a&b<c>d", "规则决定", "HTML 特殊字符，回显时必须转义"),
        S("特殊字符", "50%_off", "规则决定", "SQL LIKE 通配符 % _"),
        S("特殊字符", "a\x00b", "规则决定", "空字节（不得截断或报 5xx）"),
        S("特殊字符", "%s%s%s%n", "规则决定", "格式化字符串"),
        S("特殊字符", "{{7*7}}", "规则决定", "模板语法，回显为 49 即模板注入"),
        S("特殊字符", "${7*7}", "规则决定", "表达式语法，回显为 49 即表达式注入"),
        S("特殊字符", "null", "规则决定", "字面量 null"),
        S("特殊字符", "undefined", "规则决定", "字面量 undefined"),
        S("特殊字符", "true", "规则决定", "字面量 true"),
    ]


def probes():
    return [
        S("注入探针", "' OR '1'='1", "规则决定", "SQL 注入探针：不得返回异常数据或 5xx"),
        S("注入探针", "'; --", "规则决定", "SQL 注释截断探针"),
        S("注入探针", "<script>alert(1)</script>", "规则决定", "XSS 探针：回显处不得执行"),
        S("注入探针", '"><img src=x onerror=alert(1)>', "规则决定", "XSS 属性逃逸探针"),
        S("注入探针", "javascript:alert(1)", "规则决定", "伪协议（用于链接/跳转类字段）"),
        S("注入探针", "../../etc/passwd", "规则决定", "路径穿越探针（文件名/路径类字段）"),
        S("注入探针", "a\r\nX-Test: 1", "规则决定", "CRLF 探针（进入响应头的字段）"),
    ]


def format_values(fmt):
    table = {
        "email": [
            ("a@b.co", "应接受", "合法"), ("a+tag@b.com", "应接受", "加号标签"),
            ("A@B.COM", "应接受", "大写"), ("ab.com", "应拒绝", "无@"),
            ("a@", "应拒绝", "无域名"), ("@b.com", "应拒绝", "无本地部分"),
            ("a b@c.com", "应拒绝", "含空格"), ("a@b", "规则决定", "无顶级域"),
            ("a" * 65 + "@b.com", "应拒绝", "本地部分65字符，超RFC限制"),
            ("用户@例子.中国", "规则决定", "国际化邮箱"),
        ],
        "phone": [
            ("13800138000", "应接受", "11位合法（按中国手机号）"), ("1380013800", "应拒绝", "10位"),
            ("138001380000", "应拒绝", "12位"), ("1380013800a", "应拒绝", "含字母"),
            ("+8613800138000", "规则决定", "带国家码"), ("138 0013 8000", "规则决定", "含空格"),
            ("138-0013-8000", "规则决定", "含连字符"), ("０１２３４５６７８９０", "规则决定", "全角数字"),
        ],
        "url": [
            ("https://example.com", "应接受", "合法"), ("example.com", "规则决定", "无协议"),
            ("http://", "应拒绝", "仅协议"), ("javascript:alert(1)", "应拒绝", "伪协议"),
            ("file:///etc/passwd", "应拒绝", "本地文件协议"),
            ("https://example.com/" + "a" * 2000, "规则决定", "超长URL"),
        ],
        "date": [
            ("2024-02-29", "应接受", "闰日"), ("2023-02-29", "应拒绝", "非闰年2月29日"),
            ("2024-13-01", "应拒绝", "13月"), ("2024-00-10", "应拒绝", "0月"),
            ("0000-00-00", "应拒绝", "零日期"), ("1900-01-01", "规则决定", "极早日期"),
            ("9999-12-31", "规则决定", "极晚日期"), ("2024/01/01", "规则决定", "分隔符不同"),
            ("2024-1-1", "规则决定", "未补零"),
        ],
    }
    return [S("格式", v, e, n) for v, e, n in table.get(fmt, [])]


def integer_values(lo, hi):
    out = []
    if lo is not None:
        out += [S("边界值", lo - 1, "应拒绝", "最小-1"), S("边界值", lo, "应接受", "最小"),
                S("边界值", lo + 1, "应接受", "最小+1")]
    if hi is not None:
        out += [S("边界值", hi - 1, "应接受", "最大-1"), S("边界值", hi, "应接受", "最大"),
                S("边界值", hi + 1, "应拒绝", "最大+1")]
    out += [
        S("典型", 0, "规则决定", "零"), S("典型", -1, "规则决定", "负一"),
        S("极值", 2147483647, "规则决定", "int32 最大"), S("极值", 2147483648, "规则决定", "int32 最大+1（溢出）"),
        S("极值", -2147483648, "规则决定", "int32 最小"), S("极值", 9223372036854775807, "规则决定", "int64 最大"),
        S("类型", 1.5, "规则决定", "小数传给整数字段"), S("类型", "abc", "应拒绝", "非数字"),
        S("类型", "", "规则决定", "空串"), S("类型", "1e5", "规则决定", "科学计数法"),
        S("类型", "0x10", "规则决定", "十六进制"), S("类型", " 1 ", "规则决定", "带空格数字"),
        S("类型", "NaN", "规则决定", "NaN"), S("类型", "Infinity", "规则决定", "无穷大"),
        S("类型", None, "规则决定", "null"),
    ]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--type", choices=["string", "integer"], default="string")
    ap.add_argument("--min", type=int)
    ap.add_argument("--max", type=int)
    ap.add_argument("--format", choices=["email", "phone", "url", "date"])
    ap.add_argument("--no-probes", action="store_true")
    ap.add_argument("--csv", action="store_true")
    a = ap.parse_args()

    if a.type == "integer":
        vals = integer_values(a.min, a.max)
    else:
        vals = string_boundaries(a.min, a.max) + string_general()
        if a.format:
            vals += format_values(a.format)
        if not a.no_probes:
            vals += probes()

    if a.csv:
        w = csv.writer(sys.stdout)
        w.writerow(["类别", "值(JSON转义)", "期望倾向", "说明"])
        for v in vals:
            val = json.dumps(v["值"], ensure_ascii=False)
            if len(val) > 120:
                val = val[:100] + f'…(共{len(v["值"])}字符，请用脚本重新生成完整值)"'
            w.writerow([v["类别"], val, v["期望倾向"], v["说明"]])
    else:
        json.dump(vals, sys.stdout, ensure_ascii=False, indent=1)
        print()


if __name__ == "__main__":
    main()
