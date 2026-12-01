#!/usr/bin/env python3
"""logs.py — query cluster pod logs / node logs / events via the bastion.

Subcommands:
  pods [component] [-n NS]
  logs <component> [-n NS] [--pod NAME] [--since 30m] [--tail 500]
       [--grep PAT] [--previous] [--before N] [--after N] [--context N]
       [--max-matches N] [--container NAME | --all-containers]
  events [--warnings] [--for OBJECT] [--max N] [-n NS]
  describe <pod> [-n NS]
  describe-node <node>
  node-of <pod> [-n NS]
  hop-check <node>
  node-log <node> <file> [--any-path] [--tail N] [--grep PAT] [--before N]
                    [--after N] [--context N] [--max-matches N]
  node-journal <node> <unit> [--since 30m] [--grep PAT] [--before N]
                    [--after N] [--context N] [--max-matches N]
  node-find <node> [--name PAT] [--newer 10m|2h|1d] [--max N]
  node-exec <node> <command...> [--scenario node|network|pod]
  pause-pid <node> [--name POD] [--namespace NS]
  host-exec <host> <command...> [--scenario node|network|pod]
  host-log <host> <file> [--any-path] [--tail N] [--grep PAT] ...
  nsenter-net <node> <pid> <command...>

Discovery-first model (problem-driven two-stage troubleshooting):
* ``pods`` / ``events`` default to ``--all-namespaces``; ``logs`` resolves the
  component's pods across namespaces (fixes NO_PODS when business pods live
  outside the default namespace).  ``-n NS`` narrows explicitly.
* ``node-find`` searches the scan directory set (``conn.scan_dirs``, default:
  /var/log, /var/log/pods, /var/log/containers, /data/logs — /var/lib/kubelet
  is deliberately NOT in the set: it holds kubelet pki/ private keys)
  and lists regular files only (``-type f``), so symlinks cannot escape the set.
* ``node-log`` refuses paths outside that set unless ``--any-path`` is given —
  the one explicit escape hatch, which always echoes a warning (auditable,
  never silent).
* ``node-exec`` runs read-only diagnostic commands on a node, gated per
  scenario (node / network / pod) by a strict allow-list; nothing outside it
  can run.  Put ``--scenario`` before ``<node>``.
* ``pause-pid`` discovers the pause (sandbox) container's host PID, probing
  crictl (containerd) first and falling back to docker automatically.  Each
  ``execute_on_node`` call is a fresh shell, so the runtime→tool selection
  lives as a Python variable here — remote environment variables cannot carry
  state between calls, and shell composition would bypass the allow-list.
* ``nsenter-net`` enters a container/pause network namespace from the node and
  runs a network-allow-listed read-only command there.  The ``-t <pid> -n``
  shape is built by the script itself, so no mount/uts/ipc namespace flag can
  be injected.  Note: ``/etc/resolv.conf`` belongs to the mount namespace and
  is NOT switched — reproduce container DNS with an explicit
  ``dig @<clusterDNS>`` plus manually constructed search domains.

Grep flags mirror grep -B/-A/-C: matched lines are prefixed with their local
line number (``L<no>:``), context lines are indented, match groups are
separated by ``--``, and ``--max-matches`` caps how many hits are shown so a
broad --grep cannot flood the context window.

All remote access is routed through lib.run_kubectl / lib.execute_on_node, so the
Agent never builds host names or runs ssh/kubectl directly.
"""
import os
import re
import sys
import json
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib

OUTPUT_LIMIT = 300  # max log lines echoed back per command
DEFAULT_MAX_MATCHES = 20
DEFAULT_EVENT_LIMIT = 50
DEFAULT_FIND_LIMIT = 50
MAX_PODS_PER_READ = 20  # refuse to fan out log reads beyond this without narrowing

_CONTAINER_RE = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?")
_GLOB_RE = re.compile(r"[A-Za-z0-9_.*?\[\]/-]+")
_NODE_NAME_RE = re.compile(r"[a-z0-9.-]+")
_NAMESPACE_RE = re.compile(r"[a-z0-9-]+")

# "namespace/pod" pairs, one per line — used to discover pods across namespaces.
_POD_PAIRS_JSONPATH = r'{range .items[*]}{.metadata.namespace}/{.metadata.name}{"\n"}{end}'

# Read-only diagnostic commands allowed on a node, gated per scenario.
# Values are full-match regexes over the argument string (empty = no args).
# Anything not listed here is refused before any SSH round-trip happens.
_SCENARIO_COMMANDS: dict[str, dict[str, str]] = {
    "node": {
        "df":       r"(-h|-T|-i|-h -T|-h -i|-k|-m|-P|)",
        "free":     r"(-h|-m|-g|-k|-t|-w|--si|)",
        "vmstat":   r"([1-9][0-9]?( [1-9][0-9]?)?|-w|-a|-S [mk]|)",
        "uptime":   r"()",
        "top":      r"(-bn1|)",
        "dmesg":    r"(-T|-l [a-z,]+|--level=[a-z,]+|)",
        "pidstat":  r"([1-9][0-9]?|-d [1-9][0-9]?|)",
        "ps":       r"(aux|-ef|aux --sort=-%cpu|aux --sort=-%mem|)",
        # 只读列目录：磁盘排查定位大文件（df -h 后的下一步）。flags 与路径
        # 字符集均有界、单路径；ls 无副作用，路径含 .. 亦无逃逸面。
        "ls":       r"(-(?:l|lh|la|lah|al|alh|a)( [A-Za-z0-9_./~-]+)?"
                    r"|(?!-)[A-Za-z0-9_./~-]+|)",
    },
    "network": {
        "ss":         r"(-[a-z]+|)",
        "ip":         r"((addr|route|link|neigh)( show)?|-br (addr|link|route)|)",
        "ping":       r"((-c [1-5] )?(-w [1-9] )?[A-Za-z0-9._-]+|)",
        "dig":        r"(@[A-Za-z0-9._-]+ )?[A-Za-z0-9._-]+( (A|AAAA|CNAME|MX|NS|PTR|SOA|TXT))?|",
        "nslookup":   r"([A-Za-z0-9._-]+( [A-Za-z]+)?|)",
        "traceroute": r"([A-Za-z0-9._-]+|-[1-9][0-9]? [A-Za-z0-9._-]+|)",
        "iptables":   r"(-L|-S|-L -n|-S -n|-L -n -v|-S -n -v|-nvL|-L --line-numbers"
                      r"|-t (nat|filter|mangle) -L -n|)",
        "conntrack":  r"(-L|-L -n|)",
        # Read-only packet capture for loss-point localisation. The gate in
        # _validate_tcpdump() enforces: mandatory bounded -c, NO -w/-C/-W
        # (file writes), no -D/-Z (host facts beyond scope), and a hard cap
        # on packet count so a capture can never run unbounded.
        "tcpdump": r"",  # validated by _validate_tcpdump(), not by fullmatch
    },
    "pod": {
        "crictl": r"(ps( -a)?|pods|images|stats|inspect [a-f0-9]{8,64}"
                  r"|inspectp [a-f0-9]{8,64}"
                  r"|logs [a-f0-9]{8,64}( --tail [1-9][0-9]{0,3})?|)",
        # docker shim clusters (k8s <= 1.23): read-only pause-container PID discovery.
        # inspect is pinned to a single fixed format string -- arbitrary format
        # templates are refused, so nothing beyond State.Pid can be read.
        "docker": r"(ps( -a)?( --filter name=k8s_Pause)?"
                  r"|inspect [A-Za-z0-9_.-]+ --format '?\{\{\.State\.Pid\}\}'?|)",
    },
}


def _nonneg_int(value: str, flag: str) -> int:
    """Validate a non-negative integer CLI argument (die on garbage)."""
    if not re.fullmatch(r"[0-9]+", value):
        lib.die(f"{flag} 必须是非负整数")
    return int(value)


def _pos_int(value: str, flag: str) -> int:
    """Validate a positive integer CLI argument (0 would mean 'unlimited')."""
    if not re.fullmatch(r"[1-9][0-9]*", value):
        lib.die(f"{flag} 必须是正整数（0 会被当成不限量，禁止）")
    return int(value)


def _kubectl_duration(since: str) -> str:
    """kubectl --since 走 Go duration 解析（不认 d）；1d -> 24h 换算。

    node-journal 不经此转换：journalctl 自己的 span 语法认 d。
    """
    if since.endswith("d"):
        return f"{int(since[:-1]) * 24}h"
    return since


def _add_grep_flags(parser: argparse.ArgumentParser) -> None:
    """Attach the shared --grep/context flag set to a subparser."""
    parser.add_argument("--grep", default="")
    parser.add_argument("--before", default="0")
    parser.add_argument("--after", default="0")
    parser.add_argument("--context", default="0")
    parser.add_argument("--max-matches", default=str(DEFAULT_MAX_MATCHES))


def _grep_context_args(args) -> tuple:
    """Resolve (pattern, before, after, max_matches) with validation.

    --context overrides both --before and --after when non-zero.
    """
    before = _nonneg_int(args.before, "--before")
    after = _nonneg_int(args.after, "--after")
    context = _nonneg_int(args.context, "--context")
    if context:
        before = after = context
    max_matches = _pos_int(args.max_matches, "--max-matches")
    if args.grep:
        try:
            re.compile(args.grep)
        except re.error as exc:
            lib.die(f"--grep 正则不合法: {exc}")
    return args.grep, before, after, max_matches


def _apply_filters(lines, grep: str):
    """Plain grep: keep matching lines only (no context)."""
    if not grep:
        return lines
    pattern = re.compile(grep)
    return [line for line in lines if pattern.search(line)]


def _grep_with_context(lines, pattern: str, before: int, after: int,
                       max_matches: int):
    """grep -B/-A/-C style extraction.

    Matched lines carry an ``L<lineno>:`` prefix (lineno is the line's position
    in the fetched window), context lines are indented by five spaces, groups
    are separated by ``--``. With before == after == 0 this degrades to plain
    filtering. Returns [] when nothing matches.
    """
    regex = re.compile(pattern)
    hits = [i for i, line in enumerate(lines) if regex.search(line)]
    if not hits:
        return []
    truncated = len(hits) > max_matches
    if truncated:
        hits = hits[:max_matches]
    if before == 0 and after == 0:
        rendered = [lines[i] for i in hits]
        if truncated:
            rendered.append(
                f"(--max-matches {max_matches} reached; "
                "narrow --since or refine --grep)")
        return rendered
    hit_set = set(hits)
    keep = set()
    for i in hits:
        for j in range(max(0, i - before), min(len(lines), i + after + 1)):
            keep.add(j)
    ordered = sorted(keep)
    groups = []
    current = [ordered[0]]
    for idx in ordered[1:]:
        if idx > current[-1] + 1:
            groups.append(current)
            current = []
        current.append(idx)
    groups.append(current)
    rendered = []
    for group_no, group in enumerate(groups):
        if group_no:
            rendered.append("--")
        for i in group:
            prefix = f"L{i + 1}:" if i in hit_set else " " * 5
            rendered.append(prefix + lines[i])
    if truncated:
        rendered.append(
            f"(--max-matches {max_matches} reached; "
            "narrow --since or refine --grep)")
    return rendered


def _render_grep(lines, args):
    """Render grep output honouring --before/--after/--context/--max-matches."""
    pattern, before, after, max_matches = _grep_context_args(args)
    if pattern and (before or after):
        return _grep_with_context(lines, pattern, before, after, max_matches)
    return _apply_filters(lines, pattern)


def _tail(lines, n: int):
    return lines[-n:] if n > 0 else lines


def _pods_matching(selector: str, namespace: str) -> list[tuple[str, str]]:
    """Return (namespace, pod) pairs for *selector*.

    ``namespace == ""`` scans every namespace (the discovery default); otherwise
    the listing is narrowed to the given namespace.  The listing itself always
    goes out with ``namespace=""`` so a configured conn.namespace cannot hide
    pods from discovery.
    """
    scope = ["-n", namespace] if namespace else ["-A"]
    result = lib.run_kubectl("get", "pods", *scope, "-l", selector,
                             "-o", "jsonpath=" + _POD_PAIRS_JSONPATH,
                             namespace="", capture=True)
    _die_on_fail(result, f"kubectl get pods -l {selector}")
    pairs = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if "/" in line:
            ns, _, name = line.partition("/")
            if ns and name:
                pairs.append((ns, name))
    return pairs


# Generic label-key conventions, NOT a component whitelist: ecosystems differ
# in which key they label pods with — workloads usually app=, daemon/infra
# often k8s-app=, kubeadm/legacy control-plane component=.  No distribution
# names are hardcoded; per-component quirks belong in config (codehub
# [component].selector) or are caught by the name-substring fallback.
_LABEL_KEYS = ("app", "k8s-app", "component")


def _name_pairs(component: str, namespace: str) -> list[tuple[str, str]]:
    """Platform-agnostic catch-all: pods whose *name* contains the component.

    One full listing, matched client-side — works regardless of which label
    scheme (or none) the distribution uses.
    """
    scope = ["-n", namespace] if namespace else ["-A"]
    result = lib.run_kubectl("get", "pods", *scope,
                             "-o", "jsonpath=" + _POD_PAIRS_JSONPATH,
                             namespace="", capture=True)
    _die_on_fail(result, "kubectl get pods")
    pairs = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if "/" in line:
            ns, _, name = line.partition("/")
            if ns and name and component in name:
                pairs.append((ns, name))
    return pairs


def _pods_for_component(component: str, namespace: str) -> tuple[list, str]:
    """Resolve (namespace, pod) pairs for a component, platform-agnostically.

    Order: config override -> generic label-key candidates -> name-substring.
    Returns (pairs, how) where how describes what matched, e.g.
    "selector=app=nginx" / "name-substring=kube-controller-manager".
    """
    override = lib.selector_override(component)
    candidates = ([override] if override
                  else [f"{key}={component}" for key in _LABEL_KEYS])
    for sel in candidates:
        pairs = _pods_matching(sel, namespace)
        if pairs:
            return pairs, f"selector={sel}"
    return _name_pairs(component, namespace), f"name-substring={component}"


def _resolve_pod(pod: str, namespace: str) -> tuple[str, str]:
    """Return (namespace, pod) for *pod*, searching all namespaces when none given."""
    if namespace:
        return namespace, pod
    result = lib.run_kubectl("get", "pods", "-A",
                             "-o", "jsonpath=" + _POD_PAIRS_JSONPATH,
                             namespace="", capture=True)
    _die_on_fail(result, "kubectl get pods -A")
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if "/" in line:
            ns, _, name = line.partition("/")
            if name == pod:
                return ns, name
    lib.die(f"找不到 pod {pod}（已扫描全部 namespace；可用 -n 指定）")


def _remote_lines(result) -> list[str]:
    """Return stripped non-empty stdout lines of a check=False remote run."""
    if result is None or (result.returncode or 0) != 0:
        return []
    return [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]


def _die_on_fail(result, what: str) -> None:
    """只读命令远端失败必须显式失败，不许吞成空输出（verify 会假 PASS）。"""
    if result is None or (result.returncode or 0) != 0:
        rc = result.returncode if result else "?"
        detail = ((result.stderr or "").strip() if result else "")[:200]
        lib.die(f"{what} 失败 rc={rc}: {detail or '无 stderr'}")


def _pause_pid(node_ip: str, name: str, namespace: str) -> tuple[str, str]:
    """Discover the pause (sandbox) container's host PID, auto-detecting runtime.

    Probes crictl (containerd / CRI-O) first; on failure falls back to docker
    (dockershim, k8s <= 1.23).  Returns (pid, runtime).  The runtime→tool
    selection is a Python variable here: remote env vars cannot survive across
    execute_on_node calls (fresh shell each time), and compound shell commands
    would bypass the allow-list.
    """
    crictl_args = ["crictl", "pods", "-q"]
    if namespace:
        crictl_args += ["--namespace", namespace]
    if name:
        crictl_args += ["--name", name]
    ids = _remote_lines(lib.execute_on_node(node_ip, *crictl_args,
                                            capture=True, check=False))
    if ids:
        runtime = "containerd"
    else:
        docker_args = ["docker", "ps", "-a", "--filter", "name=k8s_Pause",
                       "--format", "{{.ID}}"]
        if name:
            docker_args += ["--filter", f"name={name}"]
        ids = _remote_lines(lib.execute_on_node(node_ip, *docker_args,
                                                capture=True, check=False))
        runtime = "docker"

    if not ids:
        lib.die(f"status=NO_PAUSE_CONTAINER name={name or 'any'} "
                f"namespace={namespace or 'any'}：节点上未发现 pause/sandbox 容器，"
                "确认目标 pod 是否已调度到该节点")
    if len(ids) > 1:
        print(f"status=AMBIGUOUS_PAUSE matches={len(ids)} runtime={runtime}")
        for sid in ids:
            print(f"  {sid}")
        print("  用 --name <pod> / --namespace <ns> 收窄后再试")
        sys.exit(1)
    sid = ids[0]

    if runtime == "containerd":
        r = lib.execute_on_node(node_ip, "crictl", "inspectp", "-o", "json", sid,
                                capture=True, check=False)
        try:
            data = json.loads((r.stdout or "") if r else "")
            pid = data["info"]["pid"]
            # crictl's info map values are JSON-encoded strings — unwrap once more.
            pid = json.loads(pid) if isinstance(pid, str) else pid
            pid = str(pid)
        except (ValueError, KeyError, TypeError):
            lib.die(f"status=PARSE_FAIL runtime=containerd sandbox={sid}："
                    "无法从 crictl inspectp 输出解析 info.pid")
        if not pid.isdigit():
            lib.die(f"status=PARSE_FAIL runtime=containerd sandbox={sid}："
                    f"info.pid 不是数字: {pid}")
    else:
        r = lib.execute_on_node(node_ip, "docker", "inspect", sid,
                                "--format", "{{.State.Pid}}",
                                capture=True, check=False)
        pid = (r.stdout or "").strip() if r else ""
        if not pid.isdigit():
            lib.die(f"status=PARSE_FAIL runtime=docker container={sid}："
                    f"docker inspect 输出不是数字: {pid}")
    return pid, runtime


# tcpdump 合法 token：只允许只读捕获相关开关，明确禁止写盘/轮转/权限切换。
_TCPDUMP_ALLOWED_FLAGS = {
    "-i", "-c", "-nn", "-n", "-tttt", "-tt", "-v", "-vv", "-vvv",
    "-s", "-q", "-e", "-X", "-XX", "-A", "-l", "-K", "-p",
}
_TCPDUMP_MAX_COUNT = 200
_TCPDUMP_VALUE_FLAGS = {"-i", "-c", "-s"}  # 必须带值的开关


def _validate_tcpdump(rest: str) -> None:
    """Validate tcpdump args: bounded capture, no file writes, no privilege changes.

    Design: tcpdump is read-only ONLY when output stays on stdout with a bounded
    packet count. We reject -w/-C/-W (write/rotate files), -D/-Z (host probes /
    privilege drop), any expression that is not a plain host/port/net filter,
    and require a -c count with a hard cap. Anything ambiguous is refused —
    an agent troubleshooting loss does not need write or host-enumeration flags.
    """
    tokens = rest.split()
    if not tokens:
        lib.die("tcpdump 需要参数；例如: tcpdump -i eth0 -c 50 -nn host 10.0.0.1")
    forbidden = {"-w", "-C", "-W", "-D", "-Z", "-r", "-F", "-G", "-z", "-Z"}
    count = None
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in forbidden:
            lib.die(f"tcpdump 参数 {tok} 被禁止（不允许写文件/轮转/主机枚举/权限切换）")
        if tok in _TCPDUMP_VALUE_FLAGS:
            if i + 1 >= len(tokens):
                lib.die(f"tcpdump 参数 {tok} 缺少值")
            val = tokens[i + 1]
            if tok == "-c":
                if not re.fullmatch(r"[1-9][0-9]*", val):
                    lib.die("tcpdump -c 必须是正整数")
                count = int(val)
                if count > _TCPDUMP_MAX_COUNT:
                    lib.die(f"tcpdump -c 上限 {_TCPDUMP_MAX_COUNT}（防止无界抓包）；"
                            f"需要更长捕获请分多次带过滤条件执行")
            elif tok == "-i":
                if not re.fullmatch(r"[A-Za-z0-9_.:-]+", val):
                    lib.die(f"tcpdump -i 接口名不合法: {val}")
            elif tok == "-s" and not re.fullmatch(r"[0-9]+", val):
                lib.die(f"tcpdump -s 必须是非负整数: {val}")
            i += 2
            continue
        if tok in _TCPDUMP_ALLOWED_FLAGS or tok.startswith("-"):
            # 已知布尔开关放行；未知 '-' 开头一律拒绝（防 DBG/注入类开关）
            if tok not in _TCPDUMP_ALLOWED_FLAGS:
                lib.die(f"tcpdump 未知或被禁止的开关: {tok}")
            i += 1
            continue
        # 位置参数：只接受 bare filter 表达式 token（host/port/net/ip/and/or/not/数字/域名）
        if not re.fullmatch(r"[A-Za-z0-9._:-]+", tok):
            lib.die(f"tcpdump 过滤表达式含非法字符: {tok}")
        i += 1
    if count is None:
        lib.die("tcpdump 必须带 -c <count> 限定抓包数量（防止无界运行）")


def _validate_node_exec(args) -> None:
    """Gate node-exec behind the per-scenario read-only allow-list (pre-network)."""
    scenario = args.scenario
    if scenario not in _SCENARIO_COMMANDS:
        lib.die(f"--scenario 只支持: {' '.join(sorted(_SCENARIO_COMMANDS))}")
    allowed = _SCENARIO_COMMANDS[scenario]
    # node-exec uses args.node_command; host-exec reuses this gate but stores
    # argv in args.host_command. Read whichever the parser provided.
    argv = getattr(args, "node_command", None)
    if argv is None:
        argv = getattr(args, "host_command", [])
    command = argv[0] if argv else ""
    if command not in allowed:
        lib.die(f"场景 {scenario} 不允许执行 {command or '(空)'}；"
                f"可用命令: {' '.join(sorted(allowed))}")
    rest = " ".join(argv[1:])
    if command == "tcpdump":
        _validate_tcpdump(rest)
        return
    if not re.fullmatch(allowed[command], rest):
        lib.die(f"参数不被允许（场景 {scenario}）: {command} {rest}")


def _validate_nsenter_net(args) -> None:
    """Gate nsenter-net: pure-digit pid + network allow-list inner command.

    A composite gate: the ``nsenter -t <pid> -n`` shape is constructed by the
    tool itself, so the agent can only supply the pid and the inner command —
    no mount/uts/ipc namespace flag can ever be injected, and the inner command
    stays inside the network scenario's read-only allow-list.
    """
    if not re.fullmatch(r"[0-9]{1,10}", args.pid):
        lib.die(f"pid 必须是宿主机进程号（纯数字，来自 crictl inspectp 的 info.pid）: {args.pid}")
    allowed = _SCENARIO_COMMANDS["network"]
    command = args.net_command[0] if args.net_command else ""
    if command not in allowed:
        lib.die(f"nsenter-net 内部命令仅限 network 场景白名单: {command or '(空)'}；"
                f"可用: {' '.join(sorted(allowed))}")
    rest = " ".join(args.net_command[1:])
    if command == "tcpdump":
        _validate_tcpdump(rest)
        return
    if not re.fullmatch(allowed[command], rest):
        lib.die(f"参数不被允许: {command} {rest}")


def _validate_args(args) -> None:
    """Validate every subcommand's arguments *before* any network access.

    Keeping validation ahead of load_connection() means bad input never costs
    an SSH round-trip and a connection failure can never mask a local error.
    """
    if getattr(args, "namespace", "") and not _NAMESPACE_RE.fullmatch(args.namespace):
        lib.die(f"namespace 不合法: {args.namespace}")

    if args.command == "logs":
        if not re.fullmatch(r"[0-9]+[smhd]", args.since):
            lib.die("--since 格式应为 30m / 2h / 1d（d 会换算为 h 传给 kubectl）")
        _pos_int(args.tail, "--tail")
        if args.container and args.all_containers:
            lib.die("-c/--container 与 --all-containers 互斥，二选一")
        if args.container and not _CONTAINER_RE.fullmatch(args.container):
            lib.die(f"容器名不合法: {args.container}")
        if args.previous and args.all_containers:
            lib.die("--previous 不能与 --all-containers 同用（需指定 -c）")
        if args.pod and not _CONTAINER_RE.fullmatch(args.pod):
            lib.die(f"pod 名不合法: {args.pod}")
        _grep_context_args(args)

    elif args.command == "events":
        _pos_int(args.max, "--max")
        if args.for_object and not _NODE_NAME_RE.fullmatch(args.for_object):
            lib.die(f"--for 对象名不合法: {args.for_object}")

    elif args.command in ("describe", "node-of"):
        if not _NODE_NAME_RE.fullmatch(args.pod):
            lib.die("pod 名不合法")

    elif args.command == "describe-node":
        if not _NODE_NAME_RE.fullmatch(args.node):
            lib.die("节点名不合法")

    elif args.command == "node-log":
        _pos_int(args.tail, "--tail")
        if not args.any_path:
            lib.validate_log_path(args.file)
        _grep_context_args(args)

    elif args.command == "node-journal":
        if not re.fullmatch(r"[A-Za-z0-9_.@-]+", args.unit):
            lib.die("unit 名不合法")
        if not re.fullmatch(r"[0-9]+[smhd]", args.since):
            lib.die("--since 格式应为 30m / 2h / 1d")
        _grep_context_args(args)

    elif args.command == "node-find":
        _pos_int(args.max, "--max")
        if args.name and not _GLOB_RE.fullmatch(args.name):
            lib.die(f"--name 只允许文件名通配字符（*.log 等）: {args.name}")
        if args.newer and not re.fullmatch(r"[0-9]+[mhd]", args.newer):
            lib.die("--newer 格式应为 10m / 2h / 1d")

    elif args.command == "node-exec":
        _validate_node_exec(args)

    elif args.command == "host-exec":
        _validate_node_exec(args)  # 复用同一套只读命令白名单（含 tcpdump 专用校验）

    elif args.command == "host-log":
        _pos_int(args.tail, "--tail")
        if not args.any_path:
            lib.validate_log_path(args.file)
        _grep_context_args(args)

    elif args.command == "nsenter-net":
        _validate_nsenter_net(args)

    elif args.command == "pause-pid":
        if args.name and not _CONTAINER_RE.fullmatch(args.name):
            lib.die(f"pod 名不合法: {args.name}")


def build_parser() -> argparse.ArgumentParser:
    """Register every subparser; handlers are cmd_* functions (see _DISPATCH)."""
    parser = argparse.ArgumentParser(prog="logs.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("pods")
    p.add_argument("component", nargs="?")
    p.add_argument("-n", "--namespace", default="")

    p = sub.add_parser("logs")
    p.add_argument("component")
    p.add_argument("-n", "--namespace", default="")
    p.add_argument("--pod", default="")
    p.add_argument("--since", default="30m")
    p.add_argument("--tail", default="500")
    _add_grep_flags(p)
    p.add_argument("--previous", action="store_true")
    p.add_argument("-c", "--container", default="")
    p.add_argument("--all-containers", action="store_true")

    p = sub.add_parser("events")
    p.add_argument("--warnings", action="store_true")
    p.add_argument("--for", dest="for_object", default="")
    p.add_argument("--max", default=str(DEFAULT_EVENT_LIMIT))
    p.add_argument("-n", "--namespace", default="")

    p = sub.add_parser("describe")
    p.add_argument("pod")
    p.add_argument("-n", "--namespace", default="")
    p = sub.add_parser("describe-node")
    p.add_argument("node")
    p = sub.add_parser("node-of")
    p.add_argument("pod")
    p.add_argument("-n", "--namespace", default="")
    p = sub.add_parser("hop-check")
    p.add_argument("node")

    p = sub.add_parser("node-log")
    p.add_argument("node")
    p.add_argument("file")
    p.add_argument("--any-path", action="store_true")
    p.add_argument("--tail", default="500")
    _add_grep_flags(p)

    p = sub.add_parser("node-journal")
    p.add_argument("node")
    p.add_argument("unit")
    p.add_argument("--since", default="30m")
    _add_grep_flags(p)

    p = sub.add_parser("node-find")
    p.add_argument("node")
    p.add_argument("--name", default="")
    p.add_argument("--newer", default="")
    p.add_argument("--max", default=str(DEFAULT_FIND_LIMIT))

    # NOTE: the positional must NOT be named "command" — that collides with the
    # subparsers' dest="command" and would shadow the subcommand name.
    p = sub.add_parser("node-exec")
    p.add_argument("--scenario", default="node", choices=sorted(_SCENARIO_COMMANDS))
    p.add_argument("node")
    p.add_argument("node_command", nargs=argparse.REMAINDER, metavar="command")

    # Arbitrary-host channels via direct-tcpip tunnel (password auth allowed).
    # NOTE: positional must NOT be named "command" (collides with subparser dest).
    p = sub.add_parser("host-exec")
    p.add_argument("--scenario", default="node", choices=sorted(_SCENARIO_COMMANDS))
    p.add_argument("host")
    p.add_argument("host_command", nargs=argparse.REMAINDER, metavar="command")

    p = sub.add_parser("host-log")
    p.add_argument("host")
    p.add_argument("file")
    p.add_argument("--any-path", action="store_true")
    p.add_argument("--tail", default="500")
    _add_grep_flags(p)

    p = sub.add_parser("nsenter-net")
    p.add_argument("node")
    p.add_argument("pid")
    p.add_argument("net_command", nargs=argparse.REMAINDER, metavar="command")

    p = sub.add_parser("pause-pid")
    p.add_argument("node")
    p.add_argument("--name", default="")
    p.add_argument("--namespace", default="")

    return parser


def main() -> None:
    """Parse, validate (pre-network), connect, then dispatch to a cmd_* handler."""
    args = build_parser().parse_args()
    _validate_args(args)   # local checks first: no wasted SSH round-trip
    lib.load_connection()  # network only after every argument is known-good
    _DISPATCH[args.command](args)


def cmd_pods(args) -> None:
    scope = ["-n", args.namespace] if args.namespace else ["-A"]
    if not args.component:
        result = lib.run_kubectl("get", "pods", *scope, "-o", "wide",
                                 namespace="", capture=True)
        _die_on_fail(result, "kubectl get pods")
        print(result.stdout.rstrip())
        return
    override = lib.selector_override(args.component)
    candidates = ([override] if override
                  else [f"{key}={args.component}" for key in _LABEL_KEYS])
    for sel in candidates:
        result = lib.run_kubectl("get", "pods", *scope, "-l", sel, "-o", "wide",
                                 namespace="", capture=True)
        _die_on_fail(result, f"kubectl get pods -l {sel}")
        body = (result.stdout or "").strip()
        if body and not body.lower().startswith("no resources"):
            print(body)
            return
    pairs = _name_pairs(args.component, args.namespace)
    if not pairs:
        print(f"status=NO_PODS component={args.component} "
              f"tried={','.join(candidates)}+name-substring "
              f"namespace={args.namespace or 'ALL'}")
        print("  已自动尝试 app=/k8s-app=/component= 标签键与 pod 名称子串；"
              "组件 label 特殊时在 codehub 配 selector 覆盖")
        return
    print(f"(label 未命中，按 pod 名称子串 '{args.component}' 匹配，共 {len(pairs)} 个)")
    for ns, name in pairs:
        print(f"{ns}/{name}")

def cmd_logs(args) -> None:
    pairs, how = _pods_for_component(args.component, args.namespace)
    if args.pod:
        pairs = [(ns, pod) for ns, pod in pairs if pod == args.pod]
    if not pairs:
        print(f"status=NO_PODS component={args.component} "
              f"matched_by={how}(0 hits) namespace={args.namespace or 'ALL'}")
        print("  已默认扫描全部 namespace，并自动尝试 app=/k8s-app=/component= "
              "标签键与 pod 名称子串；可用 -n <ns> 收窄，或检查 codehub 的 selector 配置。"
              "托管控制面集群不下发控制面 Pod，此时 NO_PODS 属真阴性")
        sys.exit(1)
    if len(pairs) > MAX_PODS_PER_READ:
        print(f"status=TOO_MANY_PODS component={args.component} "
              f"matched_by={how} count={len(pairs)}")
        print(f"  匹配 pod 超过 {MAX_PODS_PER_READ} 个；"
              "用 --pod <name> 指定单个 pod，或 -n <ns> 收窄后再读日志")
        sys.exit(1)
    extra = []
    if args.container:
        extra += ["-c", args.container]
    if args.all_containers:
        extra += ["--all-containers=true"]
    previous = ["--previous"] if args.previous else []
    failed: list[str] = []
    for ns, pod in pairs:
        print(f"=== {ns}/{pod} (since={args.since} tail={args.tail} "
              f"grep={args.grep or 'none'}) ===")
        out = lib.run_kubectl("logs", "-n", ns, pod,
                              f"--since={_kubectl_duration(args.since)}",
                              f"--tail={args.tail}", *extra, *previous,
                              namespace="", capture=True)
        if (out.returncode or 0) != 0:
            # 失败必须可见：吞成空输出会让 verify 的 expect-not 断言假 PASS
            failed.append(f"{ns}/{pod}")
            sys.stderr.write(f"warn: 读取 {ns}/{pod} 日志失败: "
                             f"{(out.stderr or '').strip()[:200]}\n")
            continue
        lines = _render_grep((out.stdout or "").splitlines(), args)
        print("\n".join(_tail(lines, OUTPUT_LIMIT)))
    if failed:
        print(f"status=REMOTE_FAIL component={args.component} "
              f"failed={' '.join(failed)}")
        print("  kubectl logs 对上述 pod 执行失败（失败≠无匹配日志）；"
              "先 describe 确认 pod/容器状态，不要把空输出当结论")
        sys.exit(1)

def cmd_events(args) -> None:
    selectors = []
    if args.warnings:
        selectors.append("type=Warning")
    if args.for_object:
        selectors.append(f"involvedObject.name={args.for_object}")
    scope = ["-n", args.namespace] if args.namespace else ["-A"]
    cmd = ["get", "events", *scope, "--sort-by=.lastTimestamp"]
    if selectors:
        cmd += ["--field-selector", ",".join(selectors)]
    result = lib.run_kubectl(*cmd, namespace="", capture=True)
    _die_on_fail(result, "kubectl get events")
    print("\n".join(_tail((result.stdout or "").splitlines(), int(args.max))))


def cmd_describe(args) -> None:
    ns, pod = _resolve_pod(args.pod, args.namespace)
    result = lib.run_kubectl("describe", "pod", "-n", ns, pod,
                             namespace="", capture=True)
    _die_on_fail(result, f"kubectl describe pod {ns}/{pod}")
    print(result.stdout.rstrip())

def cmd_describe_node(args) -> None:
    result = lib.run_kubectl("describe", "node", args.node, capture=True)
    _die_on_fail(result, f"kubectl describe node {args.node}")
    print(result.stdout.rstrip())


def cmd_node_of(args) -> None:
    ns, pod = _resolve_pod(args.pod, args.namespace)
    result = lib.run_kubectl("get", "pod", "-n", ns, pod,
                             "-o", "jsonpath=node={.spec.nodeName} hostIP={.status.hostIP}",
                             namespace="", capture=True)
    _die_on_fail(result, f"kubectl get pod {ns}/{pod}")
    print((result.stdout or "").rstrip())


def cmd_hop_check(args) -> None:
    conn = lib.load_connection()
    node_ip = lib.resolve_node_ip(args.node)
    result = lib.execute_on_node(node_ip, "true", capture=True, check=False)
    if result is not None and result.returncode == 0:
        print(f"node={args.node} ip={node_ip} status=HOP_OK")
    else:
        print(f"node={args.node} ip={node_ip} status=HOP_FAIL")
        print(f"  请确认跳板机能免密跳到该节点（ssh {conn.user}@{node_ip}）")
        sys.exit(1)

def cmd_node_log(args) -> None:
    node_ip = lib.resolve_node_ip(args.node)
    if args.any_path:
        sys.stderr.write(
            f"warn: --any-path 已启用，跳过扫描目录集校验"
            f"（路径由问题线索驱动，请确认可信）: {args.file}\n")
        real = args.file
    else:
        # Resolve the real path on the node (catches symlink escapes), then
        # re-validate it against the scan-dir set before reading.
        result = lib.execute_on_node(node_ip, "readlink", "-f", args.file,
                                     capture=True, check=False)
        real = (result.stdout or "").strip() if result else ""
        if not real:
            lib.die(f"无法解析节点路径 {args.file}")
        lib.validate_log_path(real)
    print(f"=== node {args.node}({node_ip}):{real} "
          f"(tail={args.tail} grep={args.grep or 'none'}) ===")
    out = lib.execute_on_node(node_ip, "tail", "-n", args.tail, real, capture=True)
    _die_on_fail(out, f"节点上 tail {real}")
    lines = _render_grep((out.stdout or "").splitlines(), args)
    print("\n".join(_tail(lines, OUTPUT_LIMIT)))

def cmd_node_journal(args) -> None:
    node_ip = lib.resolve_node_ip(args.node)
    print(f"=== node {args.node}({node_ip}) journal {args.unit} "
          f"(since={args.since} grep={args.grep or 'none'}) ===")
    out = lib.execute_on_node(node_ip, "journalctl", "-u", args.unit, "--no-pager",
                              f"--since=-{args.since}", capture=True)
    _die_on_fail(out, f"journalctl -u {args.unit}")
    lines = _render_grep((out.stdout or "").splitlines(), args)
    print("\n".join(_tail(lines, OUTPUT_LIMIT)))


def cmd_node_find(args) -> None:
    mtime_expr = []
    if args.newer:
        amount, unit = int(args.newer[:-1]), args.newer[-1]
        if unit == "m":
            mtime_expr = ["-mmin", f"-{amount}"]
        elif unit == "h":
            mtime_expr = ["-mmin", f"-{amount * 60}"]
        else:
            mtime_expr = ["-mtime", f"-{amount}"]
    roots = lib.scan_dirs()
    find_args = ["find", *roots, "-type", "f"]
    if args.name:
        find_args += ["-name", args.name]
    if mtime_expr:
        find_args += mtime_expr
    # Literal \t / \n escapes: find's -printf interprets them itself.
    find_args += ["-printf", "%p\\t%s\\t%TY-%Tm-%Td %TH:%TM\\n"]
    node_ip = lib.resolve_node_ip(args.node)
    result = lib.execute_on_node(node_ip, *find_args, capture=True)
    if (result.returncode or 0) != 0 and (result.stderr or "").strip():
        sys.stderr.write(f"warn: find 部分目录不可读（结果可能不完整）: "
                         f"{result.stderr.strip()[:200]}\n")
    rows: dict = {}
    for line in (result.stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            # 根目录互相重叠（/var/log 含 /var/log/pods）会重复命中，按路径去重
            rows.setdefault(parts[0], parts)
    ordered = sorted(rows.values(), key=lambda p: (p[2], p[0]), reverse=True)
    print(f"=== node {args.node}({node_ip}) find roots={' '.join(roots)} "
          f"name={args.name or '*'} newer={args.newer or 'any'} "
          f"(max={args.max}) ===")
    if not ordered:
        print("(无匹配文件)")
    for path, size, mtime in ordered[:int(args.max)]:
        print(f"{path}\t{size} bytes\t{mtime}")
    if len(ordered) > int(args.max):
        print(f"(共 {len(ordered)} 个文件，已按 --max 截断，显示最新 {args.max} 个)")

def cmd_node_exec(args) -> None:
    node_ip = lib.resolve_node_ip(args.node)
    print(f"=== node {args.node}({node_ip}) exec(scenario={args.scenario}): "
          f"{' '.join(args.node_command)} ===")
    out = lib.execute_on_node(node_ip, *args.node_command, capture=True)
    print("\n".join(_tail((out.stdout or "").splitlines(), OUTPUT_LIMIT)))
    stderr = (out.stderr or "").strip()
    if stderr:
        sys.stderr.write(stderr + "\n")
    if (out.returncode or 0) != 0:
        sys.exit(1)


def cmd_host_exec(args) -> None:
    out = lib.execute_on_host(args.host, *args.host_command, capture=True)
    print(f"=== host {args.host} exec(scenario={args.scenario}): "
          f"{' '.join(args.host_command)} ===")
    print("\n".join(_tail((out.stdout or "").splitlines(), OUTPUT_LIMIT)))
    stderr = (out.stderr or "").strip()
    if stderr:
        sys.stderr.write(stderr + "\n")
    if (out.returncode or 0) != 0:
        sys.exit(1)


def cmd_host_log(args) -> None:
    host = args.host
    if args.any_path:
        sys.stderr.write(
            f"warn: --any-path 已启用，跳过扫描目录集校验"
            f"（路径由问题线索驱动，请确认可信）: {args.file}\n")
        real = args.file
    else:
        result = lib.execute_on_host(host, "readlink", "-f", args.file,
                                     capture=True, check=False)
        real = (result.stdout or "").strip() if result else ""
        if not real:
            lib.die(f"无法解析 host {host} 路径 {args.file}")
        lib.validate_log_path(real)
    print(f"=== host {host}:{real} (tail={args.tail} grep={args.grep or 'none'}) ===")
    out = lib.execute_on_host(host, "tail", "-n", args.tail, real, capture=True)
    _die_on_fail(out, f"host 上 tail {real}")
    lines = _render_grep((out.stdout or "").splitlines(), args)
    print("\n".join(_tail(lines, OUTPUT_LIMIT)))


def cmd_nsenter_net(args) -> None:
    node_ip = lib.resolve_node_ip(args.node)
    print(f"=== node {args.node}({node_ip}) nsenter -t {args.pid} -n "
          f"{' '.join(args.net_command)} ===")
    print("note: 已进入容器网络命名空间；/etc/resolv.conf 属 mount ns 不会切换，"
          "复现容器 DNS 请显式 dig @<clusterDNS> 并手动拼接搜索域")
    out = lib.execute_on_node(node_ip, "nsenter", "-t", args.pid, "-n",
                              *args.net_command, capture=True)
    print("\n".join(_tail((out.stdout or "").splitlines(), OUTPUT_LIMIT)))
    stderr = (out.stderr or "").strip()
    if stderr:
        sys.stderr.write(stderr + "\n")
    if (out.returncode or 0) != 0:
        sys.exit(1)

def cmd_pause_pid(args) -> None:
    node_ip = lib.resolve_node_ip(args.node)
    pid, runtime = _pause_pid(node_ip, args.name, args.namespace)
    print(f"node={args.node} ip={node_ip} runtime={runtime} pid={pid}")
    print("  下一步: logs.py nsenter-net "
          f"{args.node} {pid} <network 白名单命令>")


# Subcommand -> handler. Kept in sync with build_parser(): adding a subcommand
# means a parser registration + a cmd_* function + one entry here.
_DISPATCH = {
    "pods": cmd_pods,
    "logs": cmd_logs,
    "events": cmd_events,
    "describe": cmd_describe,
    "describe-node": cmd_describe_node,
    "node-of": cmd_node_of,
    "hop-check": cmd_hop_check,
    "node-log": cmd_node_log,
    "node-journal": cmd_node_journal,
    "node-find": cmd_node_find,
    "node-exec": cmd_node_exec,
    "nsenter-net": cmd_nsenter_net,
    "pause-pid": cmd_pause_pid,
    "host-exec": cmd_host_exec,
    "host-log": cmd_host_log,
}


if __name__ == "__main__":
    main()
