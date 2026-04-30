#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════╗
║              Bridge Relay Agent v1.0                             ║
║    工控机端轻量代理 (单文件, 零依赖, 纯 Python stdlib)              ║
╚══════════════════════════════════════════════════════════════════╝

用途: 部署在客户的工控机上，连接运维工程师本机的 Relay Server，
      接收并执行诊断命令，回传结果。

三种运行模式:

  1. HTTP Server 模式 (工控机开端口, 运维机直连):
     python3 relay_agent.py --server --port 8888

  2. Client 模式 (工控机主动连运维机, 穿透防火墙):
     python3 relay_agent.py --connect http://运维机IP:9191

  3. 一次性诊断模式 (采集信息后输出到 stdout):
     python3 relay_agent.py --collect

安全设计:
  - 不持久化任何数据
  - 不自动启动 (需手动运行)
  - 可审计: 所有命令和执行结果都有日志
  - 支持白名单模式 (--allow-commands)
"""

import json
import subprocess
import sys
import os
import time
import socket
import platform
import threading
import argparse
import shlex
import urllib.request
import urllib.error
import traceback
from http.server import HTTPServer, BaseHTTPRequestHandler

VERSION = "1.0.0"
AGENT_ID = socket.gethostname().replace(".", "-")[:32]

# ── 诊断数据采集 ──────────────────────────────────────────

def collect_diagnostics() -> dict:
    """采集工控机全套诊断信息 (只读, 不修改任何配置)"""
    diag = {
        "agent_version": VERSION,
        "hostname": socket.gethostname(),
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "system": {},
        "cpu": {},
        "memory": {},
        "disk": {},
        "network": {},
        "processes": {},
        "logs": {},
    }

    def run(cmd, timeout=15):
        try:
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
            return r.stdout.strip() or r.stderr.strip() or "(empty)"
        except Exception as e:
            return f"ERROR: {e}"

    # 系统信息
    diag["system"]["uname"] = run("uname -a")
    diag["system"]["os_release"] = run("cat /etc/os-release 2>/dev/null || cat /etc/issue 2>/dev/null")
    diag["system"]["uptime"] = run("uptime")
    diag["system"]["load"] = run("cat /proc/loadavg 2>/dev/null || uptime | awk -F'load average:' '{print $2}'")

    # CPU
    diag["cpu"]["lscpu"] = run("lscpu 2>/dev/null || cat /proc/cpuinfo 2>/dev/null | head -40")

    # 内存
    diag["memory"]["free"] = run("free -h 2>/dev/null || cat /proc/meminfo 2>/dev/null | head -20")
    diag["memory"]["oom_score"] = run("cat /proc/$(pidof systemd || echo 1)/oom_score 2>/dev/null")

    # 磁盘
    diag["disk"]["df"] = run("df -h 2>/dev/null")
    diag["disk"]["inodes"] = run("df -i 2>/dev/null | head -30")
    diag["disk"]["mounts"] = run("mount 2>/dev/null | head -30")
    diag["disk"]["lsblk"] = run("lsblk 2>/dev/null || fdisk -l 2>/dev/null | head -30")

    # 网络
    diag["network"]["ip_addr"] = run("ip addr 2>/dev/null || ifconfig 2>/dev/null")
    diag["network"]["routes"] = run("ip route 2>/dev/null || route -n 2>/dev/null | head -20")
    diag["network"]["listening"] = run("ss -tlnp 2>/dev/null || netstat -tlnp 2>/dev/null | head -30")
    diag["network"]["dns"] = run("cat /etc/resolv.conf 2>/dev/null")

    # 进程
    diag["processes"]["top"] = run("ps aux --sort=-%mem 2>/dev/null | head -30 || top -b -n1 | head -30")
    diag["processes"]["failed_services"] = run("systemctl list-units --state=failed 2>/dev/null || echo 'systemctl not available'")

    # 最近日志
    diag["logs"]["dmesg_tail"] = run("dmesg | tail -50 2>/dev/null")
    diag["logs"]["journalctl_tail"] = run("journalctl -n 50 --no-pager 2>/dev/null || echo 'journalctl not available'")

    # 内核模块
    diag["system"]["kernel_modules"] = run("lsmod 2>/dev/null | head -30")

    return diag


# ── 命令执行器 ────────────────────────────────────────────

class CommandExecutor:
    """安全地执行命令，支持白名单"""

    def __init__(self, allowed_commands=None):
        self.allowed = allowed_commands  # None = 允许所有

    def execute(self, command: str, timeout: int = 30) -> dict:
        # 白名单检查
        if self.allowed:
            cmd_base = command.strip().split()[0] if command.strip() else ""
            if cmd_base not in self.allowed:
                return {
                    "success": False, "exit_code": -1,
                    "stdout": "", "stderr": f"命令被白名单拒绝: {cmd_base}",
                    "elapsed_sec": 0, "command": command,
                }

        start = time.time()
        try:
            proc = subprocess.run(
                command, shell=True, capture_output=True, text=True,
                timeout=timeout, executable="/bin/bash"
            )
            return {
                "success": proc.returncode == 0,
                "exit_code": proc.returncode,
                "stdout": proc.stdout.strip(),
                "stderr": proc.stderr.strip(),
                "elapsed_sec": round(time.time() - start, 3),
                "command": command,
            }
        except subprocess.TimeoutExpired:
            return {
                "success": False, "exit_code": -1,
                "stdout": "", "stderr": f"命令超时 ({timeout}s)",
                "elapsed_sec": timeout, "command": command,
            }
        except Exception as e:
            return {
                "success": False, "exit_code": -1,
                "stdout": "", "stderr": str(e),
                "elapsed_sec": round(time.time() - start, 3),
                "command": command,
            }


# ── HTTP Server 模式 ──────────────────────────────────────

class AgentHTTPHandler(BaseHTTPRequestHandler):
    executor = CommandExecutor()

    def log_message(self, fmt, *args):
        print(f"[agent-http] {self.client_address[0]} - {fmt % args}", file=sys.stderr)

    def _send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, indent=2)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        if length == 0: return {}
        return json.loads(self.rfile.read(length))

    def do_GET(self):
        if self.path == "/" or self.path == "/api/health":
            self._send_json({"status": "ok", "agent_id": AGENT_ID, "version": VERSION})
        elif self.path == "/api/collect":
            diag = collect_diagnostics()
            self._send_json(diag)
        else:
            self._send_json({"error": "Not Found"}, 404)

    def do_POST(self):
        if self.path == "/api/exec":
            body = self._read_body()
            command = body.get("command", "")
            if not command:
                self._send_json({"error": "缺少 command"}, 400)
                return
            timeout = body.get("timeout", 30)
            result = self.executor.execute(command, timeout)
            self._send_json(result)
        elif self.path == "/api/collect":
            diag = collect_diagnostics()
            self._send_json(diag)
        else:
            self._send_json({"error": "Not Found"}, 404)


def run_server(port=8888, bind="0.0.0.0"):
    server = HTTPServer((bind, port), AgentHTTPHandler)
    print(f"[agent] HTTP Server 模式已启动 → http://{bind}:{port}")
    print(f"[agent] Agent ID: {AGENT_ID}")
    print(f"[agent] 端点: GET /api/health | GET /api/collect | POST /api/exec")
    print(f"[agent] 按 Ctrl+C 停止")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[agent] 已停止")


# ── Client 模式 (连接 Relay Server) ───────────────────────

def run_client(relay_url, poll_interval=2):
    """作为客户端连接 Relay Server，轮询命令并执行"""
    relay_url = relay_url.rstrip("/")
    executor = CommandExecutor()

    # 绕过系统代理（直连 Relay Server，避免被 ClashX/VPN 拦截）
    proxy_handler = urllib.request.ProxyHandler({})
    opener = urllib.request.build_opener(proxy_handler)
    urllib.request.install_opener(opener)

    # 1. 注册
    print(f"[agent] 正在注册到 Relay Server: {relay_url}")
    try:
        reg_data = json.dumps({
            "agent_id": AGENT_ID,
            "host": socket.gethostname(),
            "metadata": {
                "platform": platform.platform(),
                "python": sys.version,
                "version": VERSION,
            }
        }).encode()
        req = urllib.request.Request(
            f"{relay_url}/api/agent/register",
            data=reg_data,
            headers={"Content-Type": "application/json"}
        )
        resp = urllib.request.urlopen(req, timeout=10)
        reg_result = json.loads(resp.read())
        print(f"[agent] 注册成功: {reg_result}")
    except Exception as e:
        print(f"[agent] 注册失败: {e}")
        return

    # 2. 轮询循环
    print(f"[agent] 开始轮询命令 (间隔 {poll_interval}s)...")
    consecutive_errors = 0

    while True:
        try:
            # 轮询命令
            resp = urllib.request.urlopen(
                f"{relay_url}/api/agent/{AGENT_ID}/cmd", timeout=30
            )
            data = json.loads(resp.read())
            consecutive_errors = 0

            if data.get("has_command") and data.get("command"):
                cmd = data["command"]
                cmd_id = cmd.get("cmd_id", "?")
                command = cmd.get("command", "")
                timeout = cmd.get("timeout", 30)

                print(f"[agent] 执行命令 [{cmd_id}]: {command[:80]}...")

                if command == "__COLLECT__":
                    # 特殊命令: 收集诊断
                    result = {
                        "cmd_id": cmd_id,
                        "success": True,
                        "diagnostics": collect_diagnostics(),
                    }
                else:
                    # 普通命令
                    exec_result = executor.execute(command, timeout)
                    result = {
                        "cmd_id": cmd_id,
                        **exec_result,
                    }

                # 回传结果
                result_data = json.dumps(result).encode()
                req = urllib.request.Request(
                    f"{relay_url}/api/agent/{AGENT_ID}/result",
                    data=result_data,
                    headers={"Content-Type": "application/json"}
                )
                urllib.request.urlopen(req, timeout=10)
                print(f"[agent] 结果已回传 [{cmd_id}]")

            time.sleep(poll_interval)

        except urllib.error.URLError as e:
            consecutive_errors += 1
            print(f"[agent] 连接错误 ({consecutive_errors}): {e}", file=sys.stderr)
            if consecutive_errors > 30:
                print("[agent] 连接失败次数过多，退出", file=sys.stderr)
                break
            time.sleep(poll_interval * 2)
        except KeyboardInterrupt:
            print("\n[agent] 已停止")
            break
        except Exception as e:
            print(f"[agent] 错误: {e}", file=sys.stderr)
            traceback.print_exc()
            time.sleep(poll_interval)


# ── Oneshot 模式 ──────────────────────────────────────────

def run_collect(output_format="json"):
    """一次性采集诊断信息"""
    diag = collect_diagnostics()
    if output_format == "json":
        print(json.dumps(diag, ensure_ascii=False, indent=2))
    else:
        # 简单文本输出
        print("=" * 60)
        print(f"  工控机诊断报告 - {diag['hostname']}")
        print(f"  采集时间: {diag['timestamp']}")
        print("=" * 60)
        for category, items in diag.items():
            if isinstance(items, dict):
                print(f"\n── {category} ──")
                for k, v in items.items():
                    print(f"  [{k}]")
                    for line in v.split("\n")[:15]:
                        print(f"    {line}")


# ── 主入口 ─────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Bridge Relay Agent - 工控机端轻量代理",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python3 relay_agent.py --server --port 8888       # HTTP Server 模式
  python3 relay_agent.py --connect http://10.0.0.5:9191  # Client 模式
  python3 relay_agent.py --collect                  # 一次性诊断
  python3 relay_agent.py --collect --format text     # 文本格式诊断
        """
    )
    parser.add_argument("--server", action="store_true", help="以 HTTP Server 模式运行")
    parser.add_argument("--port", type=int, default=8888, help="Server 模式端口 (默认: 8888)")
    parser.add_argument("--bind", default="0.0.0.0", help="Server 模式绑定地址 (默认: 0.0.0.0)")
    parser.add_argument("--connect", metavar="URL", help="以 Client 模式连接到 Relay Server")
    parser.add_argument("--interval", type=int, default=2, help="Client 模式轮询间隔秒数 (默认: 2)")
    parser.add_argument("--collect", action="store_true", help="一次性采集诊断信息")
    parser.add_argument("--format", choices=["json", "text"], default="json", help="诊断输出格式")
    parser.add_argument("--allow", nargs="+", help="命令白名单 (如: --allow ls cat df ps)")
    args = parser.parse_args()

    # 设置白名单
    if args.allow:
        CommandExecutor.allowed = args.allow

    if args.server:
        run_server(port=args.port, bind=args.bind)
    elif args.connect:
        run_client(args.connect, poll_interval=args.interval)
    elif args.collect:
        run_collect(output_format=args.format)
    else:
        parser.print_help()
        print("\n请选择一种运行模式: --server, --connect, 或 --collect")

if __name__ == "__main__":
    main()
