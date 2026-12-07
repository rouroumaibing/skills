#!/usr/bin/env python3
"""Extract field constraints from an OpenAPI 3.x / Swagger 2.0 document.

Usage:
  python extract_constraints.py openapi.json [-o constraints.csv]
  (YAML files work if PyYAML is installed)

Output CSV columns:
  接口, 位置, 字段路径, 类型, 格式, 必填, minLength, maxLength, pattern,
  enum, minimum, maximum, minItems, maxItems, nullable, 描述

Requires Python 3.9+ (dict merge operator).

NOTE: an API doc generated from code reflects what the code does, not what
the product intends. Use this table for cross-layer reconciliation and test
value generation, not as the source of expected results.
"""
import argparse
import csv
import json
import sys

HTTP = {"get", "post", "put", "patch", "delete", "head", "options"}
COLS = ["接口", "位置", "字段路径", "类型", "格式", "必填", "minLength", "maxLength",
        "pattern", "enum", "minimum", "maximum", "minItems", "maxItems", "nullable", "描述"]


def load(path):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if path.lower().endswith((".yaml", ".yml")):
        import yaml  # type: ignore
        return yaml.safe_load(text)
    return json.loads(text)


def resolve(doc, ref):
    node = doc
    for part in ref.lstrip("#/").split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def norm(doc, schema, seen=()):
    """Resolve $ref and merge allOf into one dict (shallow)."""
    if not isinstance(schema, dict):
        return {}
    if "$ref" in schema:
        ref = schema["$ref"]
        if ref in seen:
            return {"_cycle": ref}
        return norm(doc, resolve(doc, ref), seen + (ref,))
    if "allOf" in schema:
        merged = {k: v for k, v in schema.items() if k != "allOf"}
        props, req = dict(merged.get("properties", {})), list(merged.get("required", []))
        for sub in schema["allOf"]:
            s = norm(doc, sub, seen)
            props.update(s.get("properties", {}))
            req += s.get("required", [])
            for k, v in s.items():
                merged.setdefault(k, v)
        merged["properties"], merged["required"] = props, req
        return merged
    return schema


def emit(rows, endpoint, where, path, schema, required, desc_fallback=""):
    typ = schema.get("type", "")
    if isinstance(typ, list):  # OpenAPI 3.1 nullable
        nullable = "null" in typ
        typ = "/".join(t for t in typ if t != "null")
    else:
        nullable = bool(schema.get("nullable", False))
    rows.append({
        "接口": endpoint, "位置": where, "字段路径": path, "类型": typ,
        "格式": schema.get("format", ""), "必填": "是" if required else "否",
        "minLength": schema.get("minLength", ""), "maxLength": schema.get("maxLength", ""),
        "pattern": schema.get("pattern", ""),
        "enum": "|".join(map(str, schema["enum"])) if "enum" in schema else "",
        "minimum": schema.get("minimum", ""), "maximum": schema.get("maximum", ""),
        "minItems": schema.get("minItems", ""), "maxItems": schema.get("maxItems", ""),
        "nullable": "是" if nullable else "",
        "描述": (schema.get("description") or desc_fallback or "").replace("\n", " ")[:120],
    })


def walk(doc, rows, endpoint, where, path, schema, required, depth=0, seen=()):
    if isinstance(schema, dict) and "$ref" in schema:
        ref = schema["$ref"]
        if ref in seen:  # recursive structure: record once, do not expand again
            rows.append({c: "" for c in COLS} | {
                "接口": endpoint, "位置": where, "字段路径": path or "(body)",
                "类型": "object", "必填": "是" if required else "否",
                "描述": f"递归引用 {ref}，不再展开"})
            return
        s = norm(doc, schema, seen)  # resolve with the refs seen BEFORE this one
        seen = seen + (ref,)
    else:
        s = norm(doc, schema, seen)
    if s.get("_cycle") or depth > 8:
        return
    for key in ("oneOf", "anyOf"):
        if key in s:
            for i, sub in enumerate(s[key]):
                walk(doc, rows, endpoint, where, f"{path}<{key}{i}>", sub, required, depth + 1, seen)
            return
    typ = s.get("type")
    if typ == "object" or "properties" in s:
        reqs = set(s.get("required", []))
        if path:
            emit(rows, endpoint, where, path, s, required)
        for name, sub in (s.get("properties") or {}).items():
            walk(doc, rows, endpoint, where, f"{path}.{name}" if path else name, sub,
                 name in reqs, depth + 1, seen)
    elif typ == "array":
        emit(rows, endpoint, where, path, s, required)
        walk(doc, rows, endpoint, where, f"{path}[]", s.get("items", {}), False, depth + 1, seen)
    else:
        emit(rows, endpoint, where, path or "(body)", s, required)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("spec")
    ap.add_argument("-o", "--output")
    a = ap.parse_args()
    doc = load(a.spec)
    rows = []
    for p, item in (doc.get("paths") or {}).items():
        shared = item.get("parameters", [])
        for method, op in item.items():
            if method.lower() not in HTTP or not isinstance(op, dict):
                continue
            endpoint = f"{method.upper()} {p}"
            for prm in shared + op.get("parameters", []):
                prm = norm(doc, prm)
                loc = prm.get("in", "")
                if loc == "body":  # Swagger 2.0 body parameter
                    walk(doc, rows, endpoint, "body", "", prm.get("schema", {}), prm.get("required", False))
                    continue
                sch = prm.get("schema") or prm  # 2.0 puts type directly on the parameter
                emit(rows, endpoint, loc, prm.get("name", ""), norm(doc, sch),
                     prm.get("required", False), prm.get("description", ""))
            body = norm(doc, op.get("requestBody", {}))
            for ctype, media in (body.get("content") or {}).items():
                walk(doc, rows, endpoint, f"body({ctype})", "", media.get("schema", {}),
                     body.get("required", False))

    out = sys.stdout if not a.output else open(
        a.output, "w", newline="", encoding="utf-8-sig")
    try:
        w = csv.DictWriter(out, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)
    finally:
        if out is not sys.stdout:
            out.close()
        print(f"已写入 {a.output}：{len(rows)} 行，覆盖 {len({r['接口'] for r in rows})} 个接口",
              file=sys.stderr)


if __name__ == "__main__":
    main()
