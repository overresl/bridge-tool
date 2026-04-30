#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════╗
║              Bridge Relay Server v1.0                            ║
║    工控机运维桥接中继服务器 (运行在运维工程师本机)                  ║
╚══════════════════════════════════════════════════════════════════╝

功能:
  - 管理到工控机的 SSH 会话 (零安装方案)
  - 接受工控机上 relay_agent.py 的注册和命令轮询
  - 暴露 HTTP API 供 Claude / Claude Code 调用
  - 记录所有会话日志，方便事后审计和复盘

启动:
  python3 relay_server.py --port 9191
"""
import json, subprocess, threading, time, uuid, os, sys, shlex, logging, signal
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn

class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    """多线程 HTTP Server，支持并发请求"""
    daemon_threads = True
from urllib.parse import urlparse
from pathlib import Path
from datetime import datetime, timezone
from dataclasses import dataclass, field, asdict
from typing import Optional, Dict, List

DEFAULT_PORT = 9191
SESSION_TIMEOUT = 3600
DATA_DIR = Path.home() / ".bridge-relay"
LOG_DIR = DATA_DIR / "logs"
for d in [DATA_DIR, LOG_DIR]:
    d.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler(LOG_DIR / "server.log"), logging.StreamHandler(sys.stderr)],
)
logger = logging.getLogger("bridge-relay")

@dataclass
class Session:
    session_id: str
    session_type: str
    host: str
    port: int = 22
    username: str = "root"
    ssh_key: Optional[str] = None
    password: Optional[str] = None
    status: str = "connecting"
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    last_active: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    result_queue: List[Dict] = field(default_factory=list)
    metadata: Dict = field(default_factory=dict)

    def to_dict(self):
        d = asdict(self)
        if "password" in d:
            d["password"] = "***" if d["password"] else None
        d["result_queue"] = d["result_queue"][-20:]
        return d

class State:
    def __init__(self):
        self._lock = threading.Lock()
        self.sessions: Dict[str, Session] = {}
        self.agent_commands: Dict[str, List[Dict]] = {}
        self.agent_results: Dict[str, List[Dict]] = {}

    def add_session(self, s): 
        with self._lock: self.sessions[s.session_id] = s
    def get_session(self, sid): 
        with self._lock: return self.sessions.get(sid)
    def remove_session(self, sid): 
        with self._lock: self.sessions.pop(sid, None)
    def list_sessions(self):
        with self._lock: return [s.to_dict() for s in self.sessions.values()]
    def push_agent_cmd(self, aid, cmd):
        with self._lock:
            self.agent_commands.setdefault(aid, []).append(cmd)
    def pop_agent_cmd(self, aid):
        with self._lock:
            if aid in self.agent_commands and self.agent_commands[aid]:
                return self.agent_commands[aid].pop(0)
            return None
    def push_agent_result(self, aid, r):
        with self._lock:
            self.agent_results.setdefault(aid, []).append(r)
    def pop_agent_result(self, aid):
        with self._lock:
            if aid in self.agent_results and self.agent_results[aid]:
                return self.agent_results[aid].pop(0)
            return None
    def cleanup(self):
        with self._lock:
            now = datetime.now(timezone.utc)
            expired = []
            for sid, s in self.sessions.items():
                try:
                    last = datetime.fromisoformat(s.last_active)
                    if (now - last).total_seconds() > SESSION_TIMEOUT:
                        expired.append(sid)
                except Exception:
                    expired.append(sid)
            for sid in expired:
                self.sessions.pop(sid, None)
                logger.info(f"清理超时会话: {sid}")

state = State()

def cleanup_loop():
    while True:
        time.sleep(300)
        state.cleanup()
threading.Thread(target=cleanup_loop, daemon=True).start()

class SSHExecutor:
    @staticmethod
    def execute(host, command, username="root", port=22, ssh_key=None, password=None, timeout=30):
        ssh_cmd = ["ssh", "-o", "StrictHostKeyChecking=accept-new",
                   "-o", f"ConnectTimeout={min(timeout, 10)}",
                   "-o", "ServerAliveInterval=30",
                   "-o", "BatchMode=yes" if ssh_key and not password else "BatchMode=no",
                   "-p", str(port)]
        if ssh_key: ssh_cmd.extend(["-i", ssh_key])
        ssh_cmd.append(f"{username}@{host}")
        ssh_cmd.append(command)
        if password and not ssh_key:
            ssh_cmd = ["sshpass", "-p", password] + ssh_cmd
        start = time.time()
        try:
            proc = subprocess.run(ssh_cmd, capture_output=True, text=True, timeout=timeout)
            return {"success": proc.returncode == 0, "exit_code": proc.returncode,
                    "stdout": proc.stdout.strip(), "stderr": proc.stderr.strip(),
                    "elapsed_sec": round(time.time()-start,3), "command": command}
        except subprocess.TimeoutExpired:
            return {"success": False, "exit_code": -1, "stdout": "", "stderr": f"超时({timeout}s)", "elapsed_sec": timeout, "command": command}
        except FileNotFoundError:
            return {"success": False, "exit_code": -1, "stdout": "", "stderr": "ssh 不可用", "elapsed_sec": 0, "command": command}
        except Exception as e:
            return {"success": False, "exit_code": -1, "stdout": "", "stderr": str(e), "elapsed_sec": round(time.time()-start,3), "command": command}

    @staticmethod
    def diagnose(host, username="root", port=22, ssh_key=None, password=None, timeout=120):
        script_path = Path(__file__).parent / "diagnostics" / "full_diag.sh"
        if not script_path.exists():
            return {"success": False, "error": "诊断脚本不存在"}
        script = script_path.read_text()
        result = SSHExecutor.execute(host=host, username=username, port=port,
                                     ssh_key=ssh_key, password=password,
                                     command=f"bash -s << 'DIAG_EOF'\n{script}\nDIAG_EOF",
                                     timeout=timeout)
        result["diagnostic_type"] = "full_system_diagnostic"
        return result

class APIHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        logger.info(f"{self.client_address[0]} - {fmt % args}")

    def _send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, indent=2)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        if length == 0: return {}
        return json.loads(self.rfile.read(length))

    def _route(self, method):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")
        parts = [p for p in path.split("/") if p]

        if method == "GET" and path == "/api/health":
            return 200, {"status": "ok", "server": "bridge-relay", "version": "1.0.0",
                         "sessions": len(state.sessions), "timestamp": datetime.now(timezone.utc).isoformat()}

        if method == "GET" and path == "/api/sessions":
            return 200, {"sessions": state.list_sessions()}

        if method == "POST" and path == "/api/ssh/exec":
            body = self._read_body()
            for r in ["host", "command"]:
                if r not in body: return 400, {"error": f"缺少: {r}"}
            result = SSHExecutor.execute(
                host=body["host"], command=body["command"],
                username=body.get("username", "root"), port=body.get("port", 22),
                ssh_key=body.get("ssh_key"), password=body.get("password"),
                timeout=body.get("timeout", 30))
            return 200, result

        if method == "POST" and path == "/api/ssh/diagnose":
            body = self._read_body()
            if "host" not in body: return 400, {"error": "缺少: host"}
            result = SSHExecutor.diagnose(
                host=body["host"], username=body.get("username", "root"),
                port=body.get("port", 22), ssh_key=body.get("ssh_key"),
                password=body.get("password"), timeout=body.get("timeout", 120))
            return 200, result

        if method == "POST" and path == "/api/agent/register":
            body = self._read_body()
            agent_id = body.get("agent_id") or str(uuid.uuid4())[:8]
            session = Session(session_id=agent_id, session_type="agent",
                              host=body.get("host", "unknown"), status="active",
                              metadata=body.get("metadata", {}))
            state.add_session(session)
            logger.info(f"Agent 注册: {agent_id}")
            return 200, {"agent_id": agent_id, "status": "registered"}

        if method == "GET" and len(parts) == 4 and parts[0:2] == ["api", "agent"] and parts[3] == "cmd":
            agent_id = parts[2]
            cmd = state.pop_agent_cmd(agent_id)
            if cmd:
                s = state.get_session(agent_id)
                if s: s.last_active = datetime.now(timezone.utc).isoformat()
                return 200, {"has_command": True, "command": cmd}
            return 200, {"has_command": False, "command": None}

        if method == "POST" and len(parts) == 4 and parts[0:2] == ["api", "agent"] and parts[3] == "result":
            agent_id = parts[2]
            body = self._read_body()
            s = state.get_session(agent_id)
            if s: 
                s.last_active = datetime.now(timezone.utc).isoformat()
                s.result_queue.append(body)
            state.push_agent_result(agent_id, body)
            return 200, {"status": "received"}

        if method == "POST" and len(parts) == 4 and parts[0:2] == ["api", "agent"] and parts[3] == "exec":
            agent_id = parts[2]
            body = self._read_body()
            if "command" not in body: return 400, {"error": "缺少: command"}
            cmd_id = str(uuid.uuid4())[:8]
            cmd = {"cmd_id": cmd_id, "command": body["command"], 
                   "timeout": body.get("timeout", 30),
                   "timestamp": datetime.now(timezone.utc).isoformat()}
            state.push_agent_cmd(agent_id, cmd)
            wait = body.get("timeout", 30) + 10
            deadline = time.time() + wait
            while time.time() < deadline:
                result = state.pop_agent_result(agent_id)
                if result and result.get("cmd_id") == cmd_id:
                    return 200, result
                time.sleep(0.5)
            return 200, {"cmd_id": cmd_id, "success": False, "stdout": "", "stderr": f"Agent 响应超时({wait}s)"}

        return None

    def do_GET(self):
        r = self._route("GET")
        if r: self._send_json(r[1], r[0])
        else: self._send_json({"error": "Not Found"}, 404)

    def do_POST(self):
        r = self._route("POST")
        if r: self._send_json(r[1], r[0])
        else: self._send_json({"error": "Not Found"}, 404)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,DELETE,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Bridge Relay Server")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), APIHandler)
    print(f"\nBridge Relay Server 已启动 → http://{args.host}:{args.port}")
    print(f"日志: {LOG_DIR / 'server.log'}")
    print("API: GET /api/health | /api/sessions | POST /api/ssh/exec | /api/ssh/diagnose | /api/agent/*\n")
    def shutdown(sig, frame):
        server.shutdown()
        sys.exit(0)
    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
