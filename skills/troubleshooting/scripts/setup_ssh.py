#!/usr/bin/env python3
"""SSH 免密配置与分发工具 (setup_ssh.py)。

本脚本是 troubleshooting skill 里**配置期**的写工具（排查 scripts/ 均为只读；运行期唯一写入口是
`scripts/apply.py`，受写命令白名单 / T1/T2R/T2U/T3 授权分层 / 强制先备份约束），
由运维人员在自己的终端手动运行，用于一次性把两类免密配好：

  1) 本机  -> 跳板机        子命令 ``local``
  2) 跳板机 -> 集群节点      子命令 ``bastion``
  3) 主机密钥轮换后的信任锚点更新 子命令 ``trust-host``（必须显式指纹，
     服务端实时比对后才原子替换缓存条目；绝不自动接受新的主机身份）
  4) 已核实轮换的一条龙恢复 ``re-enroll``（显式指纹 + 清理该 host 双库旧条目（备份）
     + 更新锚点 + 输入一次密码注入公钥；绝不跳过带外核实这一信任边界；
     成功只打印一行 status=REENROLLED ... success）
  5) 按 host 清理过期主机密钥 ``clear-known-hosts``（系统 + skill 缓存双库精确匹配，
     默认 dry-run，显式 --confirm 才写盘，删前备份；不支持批量清空全部主机）
  6) 对端重装后的完整重建 ``reinstall``：检测到主机密钥变化即清理该 host 双库旧条目、
     用服务端当前指纹重新锚定、再走 ``local`` 输一次密码注入公钥。不做带外指纹比对（运维
     自行确认对端合法），但仍需显式 --confirm 才删条目，且只清该 host、删前备份。

**传输用 Paramiko（纯 Python SSH），不依赖本机 OpenSSH。** 因此 Windows 上
``ControlMaster auto + ControlPath ~/.ssh/cm/%C`` 报 ``getsockname failed: Not a socket``
的问题从根上消失——Paramiko 不读 ``~/.ssh/config``，也无需 ControlMaster socket。
密钥用 ``cryptography`` 生成（OpenSSH 格式，Paramiko 与 ssh 均可读），文件传输用 SFTP，
首密用 ``getpass``（仅交互终端）。节点跳转仍在**跳板机**上跑 ``ssh``（保留共享密钥模型）。

两类密钥、两套分发策略（核心：防止"各人各生成一套、互相覆盖机器上的配置"）：
  * **本机密钥**（个人）：每人在自己机器上各自生成 ``~/.ssh/id_ed25519``，公钥以「追加」方式
    放进跳板机 ``authorized_keys``；可逐人吊销（删一行），互不影响。
  * **跳板机密钥**（全组共享）：整组共用**一把**，只存放在跳板机上；同事通过共用这台跳板机
    天然继承对节点的免密，**不各自生成**。只有新建「并行跳板机」访问同一批节点时，才用
    ``export-bundle`` / ``import-bundle`` 把这把密钥对拷过去，且安装时幂等（已存在则拒绝覆盖），
    从机制上避免重复生成导致各节点 ``authorized_keys`` 分裂。

设计原则：
  * **幂等**：重复执行不重复追加、不覆盖既有配置（"重复配置"安全）。
  * **只追加不覆写**：``authorized_keys`` 永不整体重写；用 ``grep -qxF`` 按整行去重后再追加。
  * **密钥只生成不覆盖**：已存在则跳过；私钥权限 600，绝不外发 / 提交 git。
  * **异常不静默**：失败给出明确 status 码与下一步动作，不裸 ``pass``。
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import getpass
import io
import hashlib
import os
import re
import shlex
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402  (local module next to this script; also ensures paramiko is present)
import paramiko  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from lib import load_connection, die  # noqa: E402

HOME = Path.home()
SSH_DIR = HOME / ".ssh"
PRIVATE_KEY = SSH_DIR / "id_ed25519"
PUBLIC_KEY = SSH_DIR / "id_ed25519.pub"


# ------------------------------- 基础输出 -------------------------------
def info(message: str) -> None:
    """Print a human-readable progress line."""
    print(message)


def warn(message: str) -> None:
    """Print a non-fatal warning to stderr (never silently swallowed)."""
    sys.stderr.write(f"warn: {message}\n")


def _close(client) -> None:
    """Close a Paramiko client, logging (not swallowing) any error."""
    try:
        client.close()
    except (paramiko.SSHException, OSError) as exc:
        sys.stderr.write(f"warn: 关闭连接失败: {exc}\n")


def _exec(client, command: str, *, stdin_text=None, timeout: int = 30):
    """Run *command* over an open Paramiko client; return (returncode, stdout, stderr)."""
    stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    if stdin_text is not None:
        stdin.write(stdin_text)
        stdin.flush()
        stdin.close()
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    returncode = stdout.channel.recv_exit_status()
    return returncode, out, err


# ------------------------------- 本机密钥 -------------------------------
def ensure_ssh_dir() -> None:
    """Create ~/.ssh with strict 0700 permissions (a fresh machine may lack it)."""
    SSH_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(SSH_DIR, 0o700)


def _key_comment() -> str:
    """A stable comment for a new key: user@host."""
    try:
        login = os.getlogin()
    except OSError:
        login = os.environ.get("USER") or "user"
    return f"{login}@{socket.gethostname()}"


def read_public_key(path: Path = PUBLIC_KEY) -> str:
    """Read and sanity-check a public key line."""
    try:
        line = Path(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        die(f"读取公钥失败 {path}: {exc}")
    if not re.match(r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-\S+)\s+\S+", line):
        die(f"公钥格式异常: {path}")
    return line


def ensure_local_key() -> str:
    """Ensure a local ed25519 keypair exists; generate only if missing, never overwrite.

    Returns the public key line. Refuses to regenerate when a stale public key exists
    without its private half (that would silently invalidate an already-distributed key).
    Generation uses ``cryptography`` (pure Python), producing standard OpenSSH-format
    keys readable by both Paramiko and the ssh tooling.
    """
    ensure_ssh_dir()
    has_private = PRIVATE_KEY.exists()
    has_public = PUBLIC_KEY.exists()
    if has_private and has_public:
        os.chmod(PRIVATE_KEY, 0o600)
        info(f"[key] 本机密钥已存在，跳过生成（绝不覆盖）: {PRIVATE_KEY}")
        return read_public_key()
    if has_public and not has_private:
        die(f"发现公钥 {PUBLIC_KEY} 但缺少私钥 {PRIVATE_KEY}；"
            f"若该公钥已分发给跳板机，重新生成会导致失配。请恢复私钥或手动处理。")
    info(f"[key] 生成本机密钥（ed25519，仅此一次）: {PRIVATE_KEY}")
    key = Ed25519PrivateKey.generate()
    private_bytes = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    )
    public_body = key.public_key().public_bytes(
        serialization.Encoding.OpenSSH,
        serialization.PublicFormat.OpenSSH,
    ).decode().strip()
    public_line = f"{public_body} {_key_comment()}"
    # 私钥落盘一步到位 0600：先写后 chmod 会留下一个全局可读的窗口
    fd = os.open(str(PRIVATE_KEY), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(private_bytes)
    PUBLIC_KEY.write_text(public_line + "\n", encoding="utf-8")
    os.chmod(PUBLIC_KEY, 0o644)
    return public_line


def key_fingerprint(path: Path = PUBLIC_KEY) -> str:
    """Return the SHA256 fingerprint (ssh-keygen -lf style), or '' if unavailable."""
    if not Path(path).exists():
        return ""
    parts = read_public_key(path).split()
    if len(parts) < 2:
        return ""
    digest = hashlib.sha256(base64.b64decode(parts[1])).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


# --------------------- 主机身份：显式、可审计的信任轮换 ---------------------
# 主机密钥校验防的是中间人；TOFU 缓存只记录"首次连到的是谁"，并不等于
# "这就是正确的跳板机"。跳板机重装/迁移导致密钥轮换是正常运维事件，必须有
# 一条"人核实指纹 -> 显式确认 -> 原子替换锚点"的路径，而不是让人手改文件。
def probe_remote_key(target: str, *, timeout: int = 15):
    """Fetch the live server identity key WITHOUT consulting any known_hosts.

    A bare Paramiko Transport performs key exchange only — no auth, no
    AutoAddPolicy, no trust-store mutation. The operator must verify the
    returned fingerprint out-of-band before ``trust-host`` accepts it.
    """
    _, host, port = lib.parse_target(target)
    sock = socket.create_connection((host, port), timeout=timeout)
    transport = paramiko.Transport(sock)
    try:
        transport.connect()
        return transport.get_remote_server_key()
    finally:
        transport.close()


def _host_token(target: str) -> str:
    _, host, port = lib.parse_target(target)
    return f"[{host}]:{port}" if port != 22 else host


def cached_fingerprints(target: str) -> dict:
    """Map trusted SHA256 fingerprints -> source labels ('system'/'skill').

    Both trust stores are read: a stale entry in the user's read-only
    known_hosts must be detected, otherwise replacing only the skill cache
    would leave Paramiko rejecting the connection via its system keys.
    """
    token = _host_token(target)
    found = {}
    _, skill_hosts = lib.skill_known_hosts_path()
    sources = ((os.path.expanduser("~/.ssh/known_hosts"), "system"),
               (skill_hosts, "skill"))
    for path_name, label in sources:
        hostkeys = paramiko.hostkeys.HostKeys()
        try:
            lib._load_kh_tolerant(hostkeys, path_name)
        except FileNotFoundError:
            continue
        except Exception as exc:
            warn(f"读取 {label} known_hosts 失败: {exc}")
            continue
        try:
            # Paramiko returns None (not {}) when the host has no entry.
            entries = hostkeys.lookup(token) or {}
        except Exception:
            entries = {}
        for key in entries.values():
            if key is not None:
                found.setdefault(lib.host_key_fingerprint(key), set()).add(label)
    return found


def diagnose_host_key(target: str, *, timeout: int = 15) -> tuple:
    """Return (state, trusted_summary, live_fingerprint).

    state is MATCH / NEW / CHANGED / UNKNOWN. UNKNOWN means the probe itself
    failed (e.g. network), so the caller falls through to the normal connect
    path instead of blocking on an inconclusive preflight.
    """
    cached = cached_fingerprints(target)
    trusted = ", ".join(sorted(cached)) or "(none)"
    try:
        live = lib.host_key_fingerprint(probe_remote_key(target, timeout=timeout))
    except (paramiko.SSHException, socket.timeout, OSError) as exc:
        warn(f"主机密钥预检未完成（继续常规连接，由连接层报告具体原因）: {exc}")
        return "UNKNOWN", trusted, ""
    if not cached:
        return "NEW", trusted, live
    if live in cached:
        return "MATCH", live, live
    return "CHANGED", trusted, live


def report_host_key_changed(target: str, trusted: str, live: str) -> None:
    """输出精简状态与唯一恢复命令，运维直接复制即可。

    trusted 仅为兼容既有调用点保留在签名里；打印内容刻意最小化——运维只需要
    一条可执行的命令，不需要指纹明细或备选路径。
    """
    print(f"status=HOST_KEY_CHANGED host={target}")
    print(f"重建免密：python3 scripts/setup_ssh.py re-enroll --fingerprint {live}")


def report_banner_failure(target: str, exc: BaseException) -> None:
    """Report a pre-auth SSH banner failure with the only useful next steps.

    The server accepted TCP but never sent its banner, so neither key-based
    nor password authentication was attempted. Telling the operator to type
    a password here is false guidance (and non-TTY callers cannot do it anyway).
    """
    print(f"status=SSH_BANNER_FAILED host={target} ({exc})")
    print("  SSH 服务端接受了 TCP，但认证前未发送 banner；本机密钥与密码都还没走到。")
    print("  输入密码 / 重跑 local / 更新主机信任，都无法解决这一阶段的问题。")
    print("  请在服务端核对：sshd 是否已启动、监听端口是否正确、"
          "前端端口转发或访问控制是否放通本机来源 IP。")
    print("  服务端恢复后重新运行: python3 scripts/setup_ssh.py local")


# ------------------------------- 连接 / 远端幂等追加 -------------------------------
def _connect(target: str, *, timeout: int = 15, allow_interactive: bool = True):
    """Return a connected Paramiko client to *target*, or None on failure.

    Tries key/agent auth first; on auth failure and an interactive TTY, prompts once
    for a password (first-time setup). A non-interactive caller never hangs.
    """
    client = lib.make_ssh_client()
    try:
        lib.connect_client(client, target, timeout=timeout)
        return client
    except paramiko.AuthenticationException:
        _close(client)
        if not (allow_interactive and sys.stdin.isatty()):
            return None
        client = lib.make_ssh_client()
        try:
            password = getpass.getpass(f"建立免密：请输入 {target} 的登录密码（仅这一次）: ")
            lib.connect_client(client, target, password=password, timeout=timeout)
            return client
        except paramiko.AuthenticationException:
            warn(f"密码认证失败: {target}")
            _close(client)
            return None
        except (paramiko.BadHostKeyException, paramiko.SSHException, socket.timeout, OSError) as exc:
            _close(client)
            if lib.is_banner_failure(exc):
                raise lib.BannerFailure(str(exc)) from exc
            warn(f"连接失败 {target}: {exc}")
            return None
    except paramiko.BadHostKeyException as exc:
        warn(f"主机密钥不匹配(疑被篡改) {target}: {exc}")
        _close(client)
        return None
    except (paramiko.SSHException, socket.timeout, OSError) as exc:
        _close(client)
        if lib.is_banner_failure(exc):
            raise lib.BannerFailure(str(exc)) from exc
        warn(f"连接失败 {target}: {exc}")
        return None


def build_append_script(public_key_b64: str) -> str:
    """Remote shell that idempotently appends a base64-encoded pubkey to authorized_keys.

    The key travels base64-encoded (pure ASCII) so quoting/whitespace in the key can never
    break the remote command. ``grep -qxF`` matches the whole line, so re-runs never duplicate.
    """
    return (
        "set -e; "
        "mkdir -p ~/.ssh && chmod 700 ~/.ssh; "
        "touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys; "
        f"K=$(printf %s {public_key_b64} | base64 -d); "
        'if grep -qxF "$K" ~/.ssh/authorized_keys; then echo ALREADY; '
        'else printf \'%s\\n\' "$K" >> ~/.ssh/authorized_keys; echo APPENDED; fi'
    )


def append_public_key(target: str, public_key: str, *, timeout: int = 15,
                      allow_interactive: bool = True):
    """Idempotently trust *public_key* on *target* (user@host) over Paramiko.

    Returns 'ALREADY' / 'APPENDED' on success, or None on failure.
    """
    script = build_append_script(base64.b64encode(public_key.encode()).decode())
    client = _connect(target, timeout=timeout, allow_interactive=allow_interactive)
    if client is None:
        return None
    try:
        returncode, out, err = _exec(client, script, timeout=timeout + 10)
    except (paramiko.SSHException, socket.timeout, OSError) as exc:
        warn(f"远端执行失败 {target}: {exc}")
        return None
    finally:
        _close(client)
    status = out.strip()
    if returncode == 0 and status in ("ALREADY", "APPENDED"):
        return status
    if err.strip():
        sys.stderr.write(f"warn: {target}: {err.strip()}\n")
    return None


def verify_passwordless(target: str, *, timeout: int = 15) -> bool:
    """True when *target* accepts a passwordless login (key/agent auth only)."""
    client = lib.make_ssh_client()
    try:
        lib.connect_client(client, target, timeout=timeout)
        returncode, _, _ = _exec(client, "true", timeout=timeout)
        return returncode == 0
    except paramiko.BadHostKeyException as exc:
        raise lib.HostKeyChanged(
            target,
            lib.host_key_fingerprint(exc.key) if exc.key else "(unknown)",
            lib.host_key_fingerprint(exc.expected_key) if exc.expected_key else "(unknown)")
    except (paramiko.AuthenticationException, paramiko.SSHException,
            socket.timeout, OSError) as exc:
        if lib.is_banner_failure(exc):
            raise lib.BannerFailure(str(exc)) from exc
        return False
    finally:
        _close(client)


# ------------------------------- 跳板机->节点 bootstrap -------------------------------
_BASTION_TEMPLATE = r'''set -u
U="__USER__"
if [ ! -f "$HOME/.ssh/id_ed25519" ]; then
  mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
  ssh-keygen -t ed25519 -N "" -f "$HOME/.ssh/id_ed25519" >/dev/null 2>&1
  echo "[bastion] 已生成跳板机密钥 ~/.ssh/id_ed25519（整组共用这一把）"
else
  echo "[bastion] 跳板机密钥已存在，跳过生成（不覆盖）"
fi
chmod 600 "$HOME/.ssh/id_ed25519" 2>/dev/null || true
PUB=$(cat "$HOME/.ssh/id_ed25519.pub")
B=$(printf %s "$PUB" | base64 | tr -d '\n')
if [ "$#" -gt 0 ]; then
  NODES="$*"
else
  NODES=$(kubectl get nodes -o jsonpath='{.items[*].status.addresses[?(@.type=="InternalIP")].address}' 2>/dev/null || true)
fi
if [ -z "$NODES" ]; then
  echo "[bastion] status=NO_NODES 未发现节点；可用 --nodes <ip...> 指定"
  exit 0
fi
APPEND="set -e; mkdir -p ~/.ssh && chmod 700 ~/.ssh; touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys; K=\$(printf %s $B | base64 -d); if grep -qxF \"\$K\" ~/.ssh/authorized_keys; then echo ALREADY; else printf '%s\\n' \"\$K\" >> ~/.ssh/authorized_keys; echo APPENDED; fi"
for ip in $NODES; do
  if OUT=$(ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=8 ${U}@$ip "$APPEND" 2>/dev/null); then
    echo "[bastion] $ip -> $OUT"
  else
    echo "[bastion] status=HOP_FAIL $ip 未免密；请在跳板机手动执行: ssh-copy-id -i ~/.ssh/id_ed25519.pub ${U}@$ip"
  fi
done
'''


def bastion_bootstrap_script(user: str) -> str:
    """Render the bash bootstrap that runs ON the bastion to configure bastion->nodes."""
    return _BASTION_TEMPLATE.replace("__USER__", user)


# ------------------------------- 子命令 -------------------------------
def cmd_local(args) -> None:
    """Configure passwordless SSH from this machine to the bastion (idempotent)."""
    conn = load_connection()
    ensure_ssh_dir()

    public_key = ensure_local_key()
    fingerprint = key_fingerprint()
    if fingerprint:
        info(f"[key] 指纹: {fingerprint}")

    target = lib.bastion_target(conn, conn.public_ip)
    state, trusted, live = diagnose_host_key(target, timeout=conn.connect_timeout)
    if state == "CHANGED":
        report_host_key_changed(target, trusted, live)
        return
    info(f"[push] 追加本机公钥到跳板机 {target}（paramiko，幂等，只追加不覆盖）…")
    try:
        status = append_public_key(target, public_key)
    except lib.BannerFailure as exc:
        report_banner_failure(target, exc)
        return
    except paramiko.BadHostKeyException as exc:
        report_host_key_changed(
            target,
            lib.host_key_fingerprint(exc.expected_key) if exc.expected_key else "(unknown)",
            lib.host_key_fingerprint(exc.key) if exc.key else "(unknown)")
        return
    if status == "ALREADY":
        info(f"[push] 跳板机已信任本机公钥（重复配置，无需改动）: {target}")
    elif status == "APPENDED":
        info(f"[push] 已把本机公钥追加到跳板机 authorized_keys: {target}")
    else:
        warn(f"status=NEEDS_MANUAL_AUTH 无法自动追加公钥到 {target}"
             "（非交互终端 / 密码错误 / 网络不通）。")
        warn("       请在交互终端重跑本命令并输入一次跳板机密码。")

    try:
        verified = verify_passwordless(target)
    except lib.HostKeyChanged as exc:
        report_host_key_changed(exc.host, exc.expected, exc.got)
        return
    except lib.BannerFailure as exc:
        report_banner_failure(target, exc)
        return
    if verified:
        info(f"[verify] status=LOCAL_OK 免密登录跳板机成功: {target}")
    else:
        warn(f"[verify] status=NEEDS_MANUAL_AUTH 仍无法免密登录 {target}；请在交互终端重跑 local。")


def cmd_trust_host(args, *, allow_clear_stale: bool = False,
                   quiet: bool = False) -> None:
    """Replace the bastion trust anchor ONLY after an explicit fingerprint match.

    Non-interactive callers must pass --fingerprint. The supplied value is
    compared to the key actually served by the target at this moment, so a
    stale/typo'd value can never install a new anchor. By default the user's
    real known_hosts is never rewritten: a stale entry is reported and the
    operator handles it personally. ``allow_clear_stale`` is an internal flag
    for ``re-enroll``: after the fingerprint matches, stale entries for this
    host in BOTH stores are cleared (precise match, backed up). ``quiet``
    suppresses the trailing safety warning when the caller already handled it.
    """
    conn = load_connection()
    target = _resolve_bastion_target(args.host)
    cached = cached_fingerprints(target)
    try:
        key = probe_remote_key(target, timeout=conn.connect_timeout)
    except (paramiko.SSHException, socket.timeout, OSError) as exc:
        die(f"HOST_KEY_CHANGED 无法获取服务端主机密钥 {target}: {exc}")
    live = lib.host_key_fingerprint(key)

    if live in cached and len(cached) == 1:
        print(f"status=ALREADY host={target} fingerprint={live}")
        return

    stale_system = {fp for fp, labels in cached.items()
                    if "system" in labels and fp != live}
    if stale_system and not allow_clear_stale:
        print(f"status=HOST_KEY_CHANGED host={target}")
        print(f"  旧指纹仍在用户 ~/.ssh/known_hosts: {', '.join(sorted(stale_system))}")
        print("  本工具不改写用户 known_hosts；请本人核实后手动清理该条目再重试。")
        sys.exit(2)

    supplied = (args.fingerprint or "").strip()
    if not supplied:
        if not sys.stdin.isatty():
            report_host_key_changed(target, ", ".join(sorted(cached)) or "(none)", live)
            sys.exit(2)
        supplied = input(f"请输入带外核实后的新指纹（当前服务端为 {live}）: ").strip()
    if supplied.lower().startswith("sha256:"):
        supplied = "SHA256:" + supplied[7:]
    if supplied != live:
        die(f"FINGERPRINT_MISMATCH 指定={supplied} 服务端={live}；信任锚点未改动")

    kh_dir, skill_hosts = lib.skill_known_hosts_path()
    os.makedirs(kh_dir, exist_ok=True)
    os.chmod(kh_dir, 0o700)
    try:
        with open(skill_hosts, encoding="utf-8", errors="replace") as fh:
            old_lines = fh.read().splitlines()
    except FileNotFoundError:
        old_lines = []
    token = _host_token(target)
    if stale_system and allow_clear_stale:
        # Fingerprint already verified above — safe to touch the user's file.
        # Clear this host only, from both stores, with a backup of each.
        for p in (os.path.expanduser("~/.ssh/known_hosts"), skill_hosts):
            _clear_one_known_hosts(p, token,
                                   backup_dir=os.path.join(kh_dir, "backups"))
    kept = []
    for line in old_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            kept.append(line)
            continue
        if stripped.split()[0] == token:
            continue  # drop every stale entry for this host:port only
        kept.append(line)
    blob = base64.b64encode(key.asbytes()).decode()
    kept.append(f"{token} {key.get_name()} {blob}")
    tmp = skill_hosts + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(kept) + "\n")
    os.replace(tmp, skill_hosts)
    os.chmod(skill_hosts, 0o600)
    print(f"status=HOST_KEY_TRUSTED host={target} "
          f"old={', '.join(sorted(cached)) or '(none)'} new={live}")
    if not quiet:
        warn("仅当该指纹来自带外可信渠道时此操作才安全；本工具只更新 skill 缓存，"
             "不改写用户 known_hosts，也不触碰其他主机条目。")


def cmd_re_enroll(args) -> None:
    """One-command recovery for a host-key rotation the operator already verified.

    The trust check is deliberately reused from ``trust-host``: no anchor is
    installed without an explicitly supplied fingerprint matching the live
    server. After that check passes, stale entries for this host are cleared
    from both stores (precise match, backed up), then ``local`` enrolls the key
    (TTY => one password prompt). Sub-step chatter is captured and, on success,
    replaced by a single ``status=REENROLLED ... success`` line; on failure the
    captured output is replayed for diagnosis.
    """
    conn = load_connection()
    target = lib.bastion_target(conn, conn.public_ip)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cmd_trust_host(argparse.Namespace(host=None, fingerprint=args.fingerprint),
                       allow_clear_stale=True, quiet=True)
        cmd_local(argparse.Namespace())
    text = buf.getvalue()
    if "status=LOCAL_OK" in text:
        print(f"status=REENROLLED host={target} success 免密已重建")
    else:
        sys.stdout.write(text)


def cmd_reinstall(args) -> None:
    """Re-anchor a changed peer and re-enroll in one operator-run command.

    The fingerprint check is intentionally omitted: the operator invoking
    `reinstall` is asserting the peer was legitimately reinstalled. The live
    fingerprint is printed for the record. The MITM protection this gives up
    is explicit in the output, and `re-enroll` remains available for operators
    who want to keep the out-of-band verification step.
    """
    conn = load_connection()
    target = lib.bastion_target(conn, conn.public_ip)
    try:
        key = probe_remote_key(target, timeout=conn.connect_timeout)
    except lib.BannerFailure as exc:
        report_banner_failure(target, exc)
        return
    except (paramiko.SSHException, socket.timeout, OSError) as exc:
        die(f"REINSTALL_FAILED 无法获取服务端主机密钥 {target}: {exc}")
    live = lib.host_key_fingerprint(key)
    cached = cached_fingerprints(target)
    token = _host_token(target)
    kh_dir, skill_hosts = lib.skill_known_hosts_path()
    system_path = os.path.expanduser("~/.ssh/known_hosts")

    info(f"[reinstall] 目标 {target}")
    info(f"[reinstall] 当前服务端指纹（自动锚定，仅供留档）: {live}")
    info(f"[reinstall] 此前已信任: {', '.join(sorted(cached)) or '(none)'}")
    if live in cached:
        print(f"status=ALREADY host={target} fingerprint={live}")
        info("[reinstall] 主机密钥未变化，无需清理旧条目；继续校验免密状态。")
        cmd_status(argparse.Namespace(nodes=[]))
        return
    counts = {}
    for label, path in (("system", system_path), ("skill", skill_hosts)):
        try:
            lines = Path(path).read_bytes().splitlines(keepends=True)
        except FileNotFoundError:
            counts[label] = 0
            continue
        counts[label] = sum(1 for line in lines
                            if token in _known_hosts_line_tokens(line))
    print(f"[reinstall] 将清理该 host 旧条目: system={counts['system']} skill={counts['skill']}")
    warn("[reinstall] 本命令不核对指纹，直接信任服务端当前身份；"
         "仅当你确认对端为合法重装时继续。")
    if args.dry_run or not args.confirm:
        print("status=DRY_RUN 未删除；复核后加 --confirm 才实际清理并重建信任")
        return

    removed, split_total, backups = {}, 0, []
    for label, path in (("system", system_path), ("skill", skill_hosts)):
        n, split, backup = _clear_one_known_hosts(
            path, token, backup_dir=os.path.join(kh_dir, "backups"))
        if n:
            removed[label] = n
        split_total += split
        if backup:
            backups.append(backup)

    # Reuse trust-host's strict anchor installation: pass the live fingerprint
    # captured above, so no second probe and no fingerprint prompt is needed.
    cmd_trust_host(argparse.Namespace(host=None, fingerprint=live))
    print(f"status=HOST_KEYS_CLEARED token={token} "
          f"system={removed.get('system', 0)} skill={removed.get('skill', 0)} "
          f"multihost_kept={split_total}")
    for backup in backups:
        print(f"[reinstall] 备份: {backup}")
    info("[reinstall] 信任已重建，继续本机免密配置（交互终端会询问一次密码）…")
    cmd_local(argparse.Namespace())


def _known_hosts_line_tokens(line: bytes) -> list[str]:
    """Host tokens of one known_hosts line; hashed names are never guessed."""
    text = line.decode("utf-8", "replace").lstrip()
    if not text or text.startswith("#"):
        return []
    fields = text.split(None, 2)
    if text.startswith("@"):
        # @cert-authority / @revoked: marker, host field, key...
        if len(fields) < 3:
            return []
        host_field = fields[1]
    else:
        if len(fields) < 2:
            return []
        host_field = fields[0]
    if host_field.startswith("|"):  # hashed hostname: cannot compare safely
        return []
    return [token for token in host_field.split(",") if token]


def _clear_one_known_hosts(path: str, token: str, *, backup_dir: str) -> tuple[int, int, str]:
    """Remove one token from a store after backup; return (removed, split, backup_path).

    A multi-host line (``h1,h2 key``) is rewritten with the other hosts kept,
    never dropped whole — deleting it would silently revoke h2's trust anchor.
    """
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return 0, 0, ""
    out, removed, split = [], 0, 0
    for line in raw.splitlines(keepends=True):
        tokens = _known_hosts_line_tokens(line)
        if token not in tokens:
            out.append(line)
            continue
        removed += 1
        remaining = [t for t in tokens if t != token]
        if not remaining:
            continue  # single-host line: drop entirely
        text = line.decode("utf-8", "replace")
        lead = text[:len(text) - len(text.lstrip())]
        body = text[len(lead):]
        marker = ""
        if body.startswith("@"):
            parts = body.split(None, 2)
            marker = parts[0] + " "
            body = " ".join(parts[1:])
        host_field, sep, tail = body.partition(" ")
        out.append((lead + marker + ",".join(remaining) + sep + tail).encode("utf-8"))
        split += 1
    if not removed:
        return 0, 0, ""
    os.makedirs(backup_dir, exist_ok=True)
    os.chmod(backup_dir, 0o700)
    source = "system" if path == os.path.expanduser("~/.ssh/known_hosts") else "skill"
    backup = os.path.join(backup_dir,
                          f"known_hosts.{source}.{time.strftime('%Y%m%d-%H%M%S')}.bak")
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(raw)  # full original bytes: comments and non-UTF8 bytes survive
    mode = (os.stat(path).st_mode & 0o777) if source == "system" else 0o600
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as fh:
        fh.write(b"".join(out))
    os.chmod(tmp, mode)
    os.replace(tmp, path)
    return removed, split, backup


def cmd_clear_known_hosts(args) -> None:
    """Remove ONE host's stale entries from both trust stores; never bulk-clear."""
    target = (args.host or "").strip()
    if not target or "@" not in target:
        die("必须用 --host user@host[:port] 指定单个目标；本命令不支持批量清空全部主机")
    token = _host_token(target)
    system_path = os.path.expanduser("~/.ssh/known_hosts")
    kh_dir, skill_path = lib.skill_known_hosts_path()
    sources = (("system", system_path), ("skill", skill_path))
    counts = {}
    for label, path in sources:
        try:
            lines = Path(path).read_bytes().splitlines(keepends=True)
        except FileNotFoundError:
            counts[label] = 0
            continue
        counts[label] = sum(1 for line in lines
                            if token in _known_hosts_line_tokens(line))

    print(f"[clear] host={target} token={token}")
    for label, path in sources:
        print(f"[clear] {label}: {counts[label]} 条待删 {path}")
    if not any(counts.values()):
        print("status=ALREADY_CLEAR 两个信任库都没有该 host 的条目")
        return
    if args.dry_run or not args.confirm:
        print("status=DRY_RUN 未删除；复核后加 --confirm 才实际写盘")
        return

    removed, split_total, backups = {}, 0, []
    for label, path in sources:
        n, split, backup = _clear_one_known_hosts(
            path, token, backup_dir=os.path.join(kh_dir, "backups"))
        if n:
            removed[label] = n
        split_total += split
        if backup:
            backups.append(backup)
    print(f"status=KNOWN_HOSTS_CLEARED token={token} "
          f"system={removed.get('system', 0)} skill={removed.get('skill', 0)} "
          f"multihost_kept={split_total}")
    for backup in backups:
        print(f"[clear] 备份: {backup}")
    print("[clear] 其他主机条目、注释与证书标记均未改动；"
          "带外核实后可运行 setup_ssh.py re-enroll --fingerprint <新指纹>")


def cmd_bastion(args) -> None:
    """Configure passwordless SSH from the bastion to the cluster nodes (idempotent)."""
    conn = load_connection()
    target = lib.bastion_target(conn)

    try:
        reachable = verify_passwordless(target)
    except lib.BannerFailure as exc:
        report_banner_failure(target, exc)
        return
    except lib.HostKeyChanged as exc:
        report_host_key_changed(exc.host, exc.expected, exc.got)
        return
    if not reachable:
        warn(f"status=NEEDS_MANUAL_AUTH 本机到跳板机 {target} 未免密；请先运行 `setup_ssh.py local`。")
        return

    for node in args.nodes:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", node):
            die(f"节点标识不合法: {node}")

    script = bastion_bootstrap_script(conn.user)
    command = "bash -s" + "".join(" " + shlex.quote(node) for node in args.nodes)
    info(f"[bastion] 在跳板机 {target} 上配置到节点的免密"
         "（paramiko 触发；节点跳转仍用跳板机 ssh；幂等，只追加不覆盖）…")
    client = lib.make_ssh_client()
    try:
        lib.connect_client(client, target, timeout=conn.connect_timeout)
        returncode, out, err = _exec(client, command, stdin_text=script,
                                     timeout=conn.connect_timeout + 120)
    except (paramiko.SSHException, socket.timeout, OSError) as exc:
        die(f"连接跳板机失败 {target}: {exc}")
    finally:
        _close(client)
    for line in out.splitlines():
        print(line)
    if returncode != 0 and err.strip():
        warn(f"[bastion] 远端返回非零: {err.strip()}")


def cmd_status(args) -> None:
    """Report the current passwordless setup state (local key, bastion, nodes)."""
    conn = load_connection()
    ensure_ssh_dir()
    rows = []

    if PRIVATE_KEY.exists() and PUBLIC_KEY.exists():
        rows.append(("本机密钥", "OK", f"{PRIVATE_KEY} {key_fingerprint()}"))
    else:
        rows.append(("本机密钥", "MISSING", "运行 setup_ssh.py local 生成"))

    target = lib.bastion_target(conn, conn.public_ip)
    try:
        reachable = verify_passwordless(target)
    except lib.HostKeyChanged as exc:
        report_host_key_changed(exc.host, exc.expected, exc.got)
        return
    except lib.BannerFailure as exc:
        report_banner_failure(target, exc)
        return
    rows.append(("本机 -> 跳板机 免密", "OK" if reachable else "FAIL", target))

    if reachable and PUBLIC_KEY.exists():
        public_key_b64 = base64.b64encode(read_public_key().encode()).decode()
        check = (f'grep -qxF "$(printf %s {public_key_b64} | base64 -d)" '
                 "~/.ssh/authorized_keys")
        client = lib.make_ssh_client()
        try:
            lib.connect_client(client, target)
            returncode, _, _ = _exec(client, check)
            trusted = returncode == 0
        except (paramiko.SSHException, socket.timeout, OSError):
            trusted = False
        finally:
            _close(client)
        rows.append(("跳板机已信任本机公钥", "OK" if trusted else "NO", "authorized_keys"))

    for node in args.nodes:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", node):
            die(f"节点标识不合法: {node}")
        result = lib.execute_on_node(node, "true", check=False)
        ok = result is not None and result.returncode == 0
        rows.append((f"跳板机 -> 节点 {node}", "HOP_OK" if ok else "HOP_FAIL",
                     "" if ok else "在跳板机 ssh-copy-id 或运行 bastion 子命令"))

    width = max(len(name) for name, _, _ in rows)
    print(f"{'检查项'.ljust(width)}  状态      说明")
    print("-" * (width + 30))
    for name, status, note in rows:
        print(f"{name.ljust(width)}  {status.ljust(9)} {note}")


def _resolve_bastion_target(explicit_host):
    """Use --host if given, else the bastion from config.yaml."""
    if explicit_host:
        return explicit_host
    conn = load_connection()
    return lib.bastion_target(conn, conn.public_ip)


def cmd_export_bundle(args) -> None:
    """Export the bastion keypair to a tar for standing up a NEW parallel bastion.

    This is the ONLY case where a private key is deliberately copied: the new bastion must be
    trusted by the same nodes WITHOUT regenerating (regenerating would split node authorized_keys).
    The bundle contains a private key — transfer it over an existing trusted channel, never by
    email and never into git.
    """
    target = _resolve_bastion_target(args.host)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    remote_tar = f"/tmp/ts-bastion-key-{stamp}.tar.gz"

    make = ("set -e; umask 077; "
            'if [ ! -f ~/.ssh/id_ed25519 ]; then echo "status=NO_KEY 跳板机还没有密钥，'
            '请先运行 bastion 子命令"; exit 3; fi; '
            f"tar -czf {remote_tar} -C ~/.ssh id_ed25519 id_ed25519.pub && sha256sum {remote_tar}")

    client = lib.make_ssh_client()
    try:
        lib.connect_client(client, target)
        returncode, out, err = _exec(client, make, timeout=60)
        if returncode != 0:
            die(f"导出失败（{target}）: {(err or out).strip()}")
        sftp = client.open_sftp()
        sftp.get(remote_tar, args.out)
        sftp.close()
        # 包内是共享私钥：本地落盘立即收紧权限，不赌 umask
        os.chmod(args.out, 0o600)
        _exec(client, f"rm -f {remote_tar}", timeout=15)
    except (paramiko.SSHException, socket.timeout, OSError) as exc:
        die(f"导出失败（{target}）: {exc}")
    finally:
        _close(client)

    restore = args.out + ".RESTORE.md"
    Path(restore).write_text(
        "# 跳板机密钥对（含私钥，敏感）\n\n"
        f"- 来源跳板机: {target}\n"
        f"- 打包时间: {stamp}\n"
        "- 内容: id_ed25519 + id_ed25519.pub\n\n"
        "## 用途\n"
        "仅在**新建并行跳板机**、需访问**同一批节点**时使用，避免重新生成密钥导致节点 "
        "authorized_keys 分裂。\n\n"
        "## 安装（幂等，已存在则拒绝覆盖）\n"
        f"```\npython3 setup_ssh.py import-bundle {Path(args.out).name} --host root@<新跳板机IP>\n```\n\n"
        "## 纪律\n"
        "- 只通过既有可信通道传输；禁止邮件 / 聊天工具 / 提交 git。\n"
        "- 用后即焚；怀疑泄露就在所有节点删掉对应公钥行。\n",
        encoding="utf-8")
    info(f"[export] status=EXPORTED 已导出跳板机密钥对: {args.out}")
    info(f"[export] 恢复说明: {restore}")
    warn("[export] 包含私钥！请安全传输，禁止邮件/提交 git；仅供新建并行跳板机使用。")


def cmd_import_bundle(args) -> None:
    """Install a bastion keypair bundle onto a bastion; idempotent, never overwrites."""
    target = args.host
    stamp = time.strftime("%Y%m%d-%H%M%S")
    remote_tar = f"/tmp/ts-bastion-key-import-{stamp}.tar.gz"

    install = (
        "set -e; mkdir -p ~/.ssh && chmod 700 ~/.ssh; "
        f'D=$(mktemp -d); tar -xzf {remote_tar} -C "$D"; '
        'if [ -f ~/.ssh/id_ed25519 ]; then '
        'echo "status=EXISTS 目标跳板机已有密钥，已保留（不覆盖）。若确需替换请手动处理。"; '
        f'rm -rf "$D" {remote_tar}; exit 0; fi; '
        'mv "$D/id_ed25519" ~/.ssh/id_ed25519; '
        'mv "$D/id_ed25519.pub" ~/.ssh/id_ed25519.pub; '
        "chmod 600 ~/.ssh/id_ed25519; chmod 644 ~/.ssh/id_ed25519.pub; "
        f'rm -rf "$D" {remote_tar}; '
        'echo "status=INSTALLED 已安装跳板机密钥对（未重新生成，各节点 authorized_keys 继续有效）"'
    )

    client = lib.make_ssh_client()
    try:
        lib.connect_client(client, target)
        sftp = client.open_sftp()
        sftp.put(args.file, remote_tar)
        sftp.close()
        returncode, out, err = _exec(client, install, timeout=60)
    except (paramiko.SSHException, socket.timeout, OSError) as exc:
        die(f"导入失败（{target}）: {exc}")
    finally:
        _close(client)
    for line in out.splitlines():
        print(line)
    if returncode != 0 and err.strip():
        warn(f"[import] 远端返回非零: {err.strip()}")


# ------------------------------- 入口 -------------------------------
def build_parser() -> argparse.ArgumentParser:
    """Build the CLI: local / bastion / status / export-bundle / import-bundle."""
    parser = argparse.ArgumentParser(
        prog="setup_ssh.py",
        description="SSH 免密配置与分发工具（Paramiko，幂等；本 skill 唯一允许写操作的脚本）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "两类密钥 / 两套分发:\n"
            "  local   : 每人在本机生成个人密钥，公钥追加到跳板机（可逐人吊销）\n"
            "  bastion : 全组共用一把跳板机密钥，追加到各节点（同事共用跳板机天然继承）\n"
            "  export-bundle / import-bundle : 仅新建并行跳板机时拷贝这把共享密钥对（禁私发）\n"
            "  trust-host : 主机密钥轮换后，人工核实指纹并显式更新信任锚点\n"
            "  re-enroll : 已核实轮换后一条命令完成信任更新 + 输一次密码注入公钥\n"
            "  clear-known-hosts : 按 host 精确清理两处旧密钥条目（默认 dry-run，不支持批量）\n"
            "  reinstall : 对端重装后一条命令重建信任与免密（清理旧条目 + 自动重新锚定 + 一次密码；\n"
            "              不核对指纹，需显式 --confirm，默认 dry-run）\n"))
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("local", help="配置 本机 -> 跳板机 免密（幂等）",
                   description="生成个人密钥（若无）并把公钥幂等追加到跳板机；传输用 Paramiko。")

    p_bastion = sub.add_parser("bastion", help="配置 跳板机 -> 节点 免密（在跳板机上执行，幂等）",
                               description="确保跳板机共用密钥存在，并把其公钥幂等追加到各节点。")
    p_bastion.add_argument("--nodes", nargs="*", default=[],
                           help="指定节点 IP/主机名；缺省用跳板机 kubectl 自动发现")

    p_status = sub.add_parser("status", help="体检当前免密状态",
                              description="检查本机密钥、到跳板机免密、以及（可选）到节点免密。")
    p_status.add_argument("--nodes", nargs="*", default=[], help="要检查免密的节点 IP/主机名")

    p_trust = sub.add_parser(
        "trust-host",
        help="人工核实后更换跳板机主机密钥信任锚点（必须显式给出指纹）",
        description="实时取服务端密钥并要求 --fingerprint 与之严格相等；"
                    "非交互终端不提供指纹则拒绝。原子替换 skill 缓存中该主机条目。")
    p_trust.add_argument("--host", help="跳板机 user@host[:port]；缺省取 config.yaml")
    p_trust.add_argument("--fingerprint", help="带外核实的 SHA256 指纹；必须与服务端实际密钥一致")

    p_re = sub.add_parser(
        "re-enroll",
        help="已核实的主机密钥轮换后，一条命令恢复免密（信任更新 + 一次密码注入）",
        description="复用 trust-host 的严格指纹比对更新信任锚点，随后执行 local 流程；"
                    "带外核实不可省略，非交互终端必须显式给出 --fingerprint。")
    p_re.add_argument("--fingerprint",
                      help="带外核实的 SHA256 指纹；必须与服务端实时密钥严格相等")

    p_clear = sub.add_parser(
        "clear-known-hosts",
        help="按 host 精确清理系统/缓存中的旧主机密钥条目（默认 dry-run）",
        description="只删除指定 user@host[:port] 的条目，其他主机不受影响；"
                    "需显式 --confirm 才写盘，删前自动备份。不支持批量清空。")
    p_clear.add_argument("--host", required=True,
                         help="目标 user@host[:port]；精确匹配，不做子串匹配")
    p_clear.add_argument("--confirm", action="store_true",
                         help="显式确认删除（无此开关只输出计划）")
    p_clear.add_argument("--dry-run", action="store_true",
                         help="只输出将删条目，不写盘（即使有 --confirm）")

    p_reinstall = sub.add_parser(
        "reinstall",
        help="对端重装后一条命令重建信任与免密（不核对指纹，显式 --confirm 才写盘）",
        description="检测主机密钥变化后，清理该 host 双库旧条目（备份），以服务端当前指纹"
                    "自动重新锚定，再执行 local 输一次密码注入公钥。不做带外核实；"
                    "如需保留该防线请用 re-enroll。默认 dry-run。")
    p_reinstall.add_argument("--host", help="跳板机 user@host[:port]；缺省取 config.yaml")
    p_reinstall.add_argument("--confirm", action="store_true",
                             help="显式确认删除旧条目并重建信任（无此开关只输出计划）")
    p_reinstall.add_argument("--dry-run", action="store_true",
                             help="只输出计划，不写盘（即使有 --confirm）")

    p_export = sub.add_parser("export-bundle", help="导出跳板机密钥对（给新并行跳板机）",
                              description="经 SFTP 打包跳板机 id_ed25519(.pub) 到 tar；含私钥，仅限可信通道传输。")
    p_export.add_argument("--host", help="跳板机 user@ip；缺省取 config.yaml 的跳板机")
    p_export.add_argument("--out", default=f"bastion-key-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz",
                          help="导出文件路径")

    p_import = sub.add_parser("import-bundle", help="在跳板机上安装密钥对（幂等，不覆盖）",
                              description="把 export-bundle 的 tar 经 SFTP 安装到目标跳板机；已存在密钥则拒绝覆盖。")
    p_import.add_argument("file", help="export-bundle 生成的 tar 文件")
    p_import.add_argument("--host", required=True, help="目标跳板机 user@ip")

    return parser


_DISPATCH = {
    "local": cmd_local,
    "bastion": cmd_bastion,
    "status": cmd_status,
    "trust-host": cmd_trust_host,
    "re-enroll": cmd_re_enroll,
    "clear-known-hosts": cmd_clear_known_hosts,
    "reinstall": cmd_reinstall,
    "export-bundle": cmd_export_bundle,
    "import-bundle": cmd_import_bundle,
}


def main() -> None:
    """Entry point: parse args and dispatch to the selected subcommand."""
    args = build_parser().parse_args()
    info("== setup_ssh.py：本 skill 唯一允许写操作的配置工具，请由运维人员手动运行 ==")
    _DISPATCH[args.command](args)


if __name__ == "__main__":
    main()
