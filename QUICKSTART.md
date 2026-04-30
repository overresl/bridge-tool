# Bridge Tool — 快速上手（在你的 Mac 上操作）

## 第一步：复制工具到你电脑

```bash
# 在 Mac 终端执行：
cp -r "/Users/zhangliang/Library/Application Support/Claude-3p/local-agent-mode-sessions/c91c9e8a-9c19-4cb4-af97-7d3cb79f85b9/00000000-0000-4000-8000-000000000001/local_6b956090-a892-4d32-a68f-32b4734b13b0/outputs/bridge-tool" ~/bridge-tool

cd ~/bridge-tool
chmod +x bridge ssh_bridge.sh diagnostics/full_diag.sh
ls -la
```

预期输出: 看到 6 个文件

---

## 第二步：启动 Relay Server

```bash
python3 relay_server.py --port 9191
```

预期输出:
```
Bridge Relay Server 已启动 → http://127.0.0.1:9191
日志: /home/你的用户名/.bridge-relay/logs/server.log
API: GET /api/health | /api/sessions | POST /api/ssh/exec | ...
```

**保持这个终端开着。** 新开另一个终端做后续操作。

---

## 第三步：测试 API（新终端）

```bash
# 健康检查
curl http://127.0.0.1:9191/api/health
```

预期输出:
```json
{"status":"ok","server":"bridge-relay","version":"1.0.0","sessions":0,...}
```

---

## 第四步：连接工控机

### 场景 A — 工控机 SSH 可达（最常用）

```bash
cd ~/bridge-tool

# 测试连接
./bridge ssh test 192.168.1.100

# 执行一条命令
./bridge ssh exec 192.168.1.100 "free -h && df -h"

# 全套诊断
./bridge ssh diagnose 192.168.1.100

# 收集日志到本地
./bridge ssh collect 192.168.1.100 ./logs/
```

### 场景 B — 工控机可运行脚本（Agent 模式）

**在你的 Mac 上（Relay Server 已启动）:**

找一下你的本机 IP:
```bash
ifconfig | grep "inet " | grep -v 127.0.0.1
```

**在工控机上（复制 relay_agent.py 过去后）:**

```bash
python3 relay_agent.py --connect http://你的Mac的IP:9191
```

预期输出:
```
[agent] 正在注册到 Relay Server: http://192.168.x.x:9191
[agent] 注册成功
[agent] 开始轮询命令...
```

**回到你的 Mac 终端:**

```bash
# 查看是否注册成功
./bridge agent list

# 向工控机发送命令（Agent 自动执行并回传）
./bridge agent wait icc-debian-01 "free -h && df -h && uptime"

# 采集全套诊断
./bridge agent wait icc-debian-01 "__COLLECT__"
```

---

## 第五步：跟 Claude 协作

在 Cowork 中，你可以让我（Claude）直接调用 bridge 工具。

举个实际例子 —— 假设工控机报告 "power-scada 服务异常":

```
你: "客户 192.168.1.200 的 power-scada 服务报错了，帮我排查"
    ↓
我（Claude）会依次执行:
    ./bridge ssh exec 192.168.1.200 "systemctl status power-scada"
    ./bridge ssh exec 192.168.1.200 "journalctl -u power-scada -n 100 --no-pager"
    ./bridge ssh exec 192.168.1.200 "free -h && df -h"
    ↓
    分析输出 → 给出根因和修复建议
    ↓
    你确认后，我给出修复命令，你执行。
```

---

## 环境说明

| 组件 | 运行位置 | 要求 |
|------|---------|------|
| relay_server.py | 你的 Mac | Python 3.6+ |
| relay_agent.py | 工控机 | Python 3.6+ (纯 stdlib) |
| ssh_bridge.sh | 你的 Mac | bash + ssh |
| bridge (CLI) | 你的 Mac | bash + curl + python3 |

## 停止

```bash
# 停止 Relay Server
./bridge relay stop

# 或直接 Ctrl+C 在 server 所在终端
```
