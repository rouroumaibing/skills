#!/usr/bin/env python3
"""Check whether this environment can do AI hands-on execution (Stage 3).

Usage:
  python check_env.py [--url https://test.example.com] [--install]

Checks: shell, Python Playwright, browser binary, real headless launch,
and (optionally) whether the target URL is reachable from here.
--install : try `pip install playwright` and `playwright install chromium`
            when they are missing (may fail if the network is restricted).

Prints a verdict line:  VERDICT: FULL | BROWSER_NO_TARGET | NO_BROWSER
Exit code 0 = browser can launch, 1 = it cannot.
"""
import argparse
import glob
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request


def run(cmd, timeout):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except Exception as e:  # noqa: BLE001
        return 1, f"{type(e).__name__}: {e}"


def has_py_playwright():
    try:
        import playwright  # noqa: F401
        from importlib.metadata import version
        return True, version("playwright")
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def find_browsers():
    found = []
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH"),
             os.path.expanduser("~/.cache/ms-playwright"),
             "/ms-playwright", "/opt/ms-playwright"]
    for r in filter(None, roots):
        found += glob.glob(os.path.join(r, "chromium*"))
    for name in ("chromium", "chromium-browser", "google-chrome", "chrome"):
        p = shutil.which(name)
        if p:
            found.append(p)
    return found


def try_launch():
    code = (
        "from playwright.sync_api import sync_playwright\n"
        "with sync_playwright() as p:\n"
        "    b = p.chromium.launch(headless=True)\n"
        "    pg = b.new_page()\n"
        "    pg.goto('data:text/html,<title>ok</title><h1>hi</h1>')\n"
        "    print('title=' + pg.title())\n"
        "    b.close()\n"
    )
    return run([sys.executable, "-c", code], 60)


def check_url(url):
    req = urllib.request.Request(url, headers={"User-Agent": "test-case-factory-check"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return True, f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        reason = e.headers.get("x-deny-reason") if e.headers else None
        if reason:
            return False, f"HTTP {e.code}，被出口代理拒绝：{reason}（需在网络设置里放行该域名）"
        # 4xx/5xx from the server still means the host is reachable
        return True, f"HTTP {e.code}（可达，但返回了错误码，可能需要登录）"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url")
    ap.add_argument("--install", action="store_true")
    a = ap.parse_args()

    print("== 能力自检 ==")
    print("[shell]       可用（本脚本正在运行）")

    ok_py, info = has_py_playwright()
    if not ok_py and a.install:
        print("[playwright]  未安装，尝试 pip install ...")
        code, out = run([sys.executable, "-m", "pip", "install", "playwright",
                         "--break-system-packages", "-q"], 120)
        print("              ", "成功" if code == 0 else f"失败: {out[-200:]}")
        ok_py, info = has_py_playwright()
    print(f"[playwright]  {'已安装 ' + info if ok_py else '未安装 — ' + info}")

    browsers = find_browsers()
    if ok_py and not browsers and a.install:
        print("[browser]     未找到浏览器，尝试 playwright install chromium ...")
        code, out = run([sys.executable, "-m", "playwright", "install", "chromium"], 150)
        print("              ", "成功" if code == 0 else f"失败: {out[-300:]}")
        browsers = find_browsers()
    print(f"[browser]     {'找到: ' + browsers[0] if browsers else '未找到 Chromium/Chrome'}")

    launched = False
    if ok_py:
        code, out = try_launch()
        launched = code == 0
        print(f"[launch]      {'无头浏览器可启动 (' + out.splitlines()[-1] + ')' if launched else '启动失败 — ' + out[-300:]}")
    else:
        print("[launch]      跳过（Playwright 未安装）")

    reachable = None
    if a.url:
        reachable, msg = check_url(a.url)
        print(f"[target]      {a.url} → {'可达' if reachable else '不可达'}：{msg}")
    else:
        print("[target]      未提供 --url，未检测目标环境可达性")

    print("\n注意：脚本只能检测本机/沙箱里的 Playwright。若你另有 Playwright MCP、")
    print("浏览器自动化扩展或 computer use 工具，请由 AI 对照自己的工具列表确认。")
    print("命令类步骤能否在目标服务器执行（ssh/内网），脚本无法检测，需向用户确认。")

    if launched and (reachable or reachable is None):
        verdict = "FULL" if reachable else "FULL_UNVERIFIED_TARGET"
    elif launched and reachable is False:
        verdict = "BROWSER_NO_TARGET"
    else:
        verdict = "NO_BROWSER"
    print(f"\nVERDICT: {verdict}")
    return 0 if launched else 1


if __name__ == "__main__":
    sys.exit(main())
