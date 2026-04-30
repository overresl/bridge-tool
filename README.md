# Bridge Tool — 工控机运维桥接工具

> 让 Claude / Claude Code 能够安全地分析远程工控机的故障，无需在工控机上安装任何 Agent 软件。

## 解决了什么问题

电力系统工控机（Debian/CentOS/Ubuntu）出现故障时，运维工程师通常需要：
1. 现场登录机器查看日志
2. 凭借经验逐一排查
3. 无法利用 AI Agent 辅助分析（因为安全合规限制）

**Bridge Tool** 在你的本机和工控机之间架设一座桥，把工控机的报错信息、日志、状态"转发"给本机的 Claude 分析，Claude 给出诊断建议和修复命令，你再通过桥接工具执行到工控机上。

## 架构

```
┌─────────────────────────────┐      SSH / HTTP       ┌──────────────────────┐
│  工控机 (Debian/CentOS/...) │ ◄───────────────────► │  你的笔记本电脑        │
│                             │                       │                      │
│  方案A: 不需要任何额外软件    │                       │  Relay Server :9191  │
│         只要 SSH 可达即可    │                       │  ├─ SSH 通道          │
│                             │                       │  ├─ Agent 通道        │
│  方案B: 运行 relay_agent.py │                       │  └─ 日志审计          │
│         (单文件, 可审计)     │                       │                      │
│                             │                       │  Claude/Cowork       │
│  方案C: 批量采集 → U盘拷出   │                       │  调用 bridge CLI ────┤
│         手动传给 Claude 分析 │                       │                      │
└─────────────────────────────┘                       └──────────────────────┘
```

## 三种使用方案

### 方案 A: SSH 零安装（推荐首选）

工控机只需开启 SSH，不需安装任何东西。

```bash
# 1. 测试连接
./bridge ssh test 192.168.1.100

# 2. 执行单条命令
./bridge ssh exec 192.168.1.100 "df -h"

# 3. 全套诊断
./bridge ssh diagnose 192.168.1.100

# 4. 收集日志文件到本地
./bridge ssh collect 192.168.1.100 ./logs/

# 5. 指定用户名和端口
./bridge ssh exec 192.168.1.100 "systemctl status myapp" admin 2222

# 6. 使用 SSH 密钥
./bridge ssh diagnose 192.168.1.100 root 22 ~/.ssh/customer_key
```

Claude 可以直接用这些命令获取信息：

```
Claude: 让我看看这个机器的内存和磁盘状态
→ ./bridge ssh exec 192.168.1.100 "free -h && df -h"

Claude: 内存看起来正常，检查一下有没有 OOM 记录
→ ./bridge ssh exec 192.168.1.100 "dmesg | grep -i 'out of memory'"

Claude: 发现 OOM 记录，检查哪个进程被杀了
→ ./bridge ssh exec 192.168.1.100 "grep -i 'killed process' /var/log/syslog | tail -20"
```

### 方案 B: Agent 模式（更强功能，穿透防火墙）

工控机可以临时运行一个 Python 脚本时适用。

**Step 1: 在本机启动 Relay Server**

```bash
./bridge relay start
# → Relay Server 已启动 (端口: 9191)
```

**Step 2: 在工控机上运行 Agent**

```bash
# 方式1: 工控机主动连接过来（可穿透防火墙）
python3 relay_agent.py --connect http://你的本机IP:9191

# 方式2: 工控机开启 HTTP 服务（你的本机直连工控机）
python3 relay_agent.py --server --port 8888

# 方式3: 带命令白名单（安全加固）
python3 relay_agent.py --connect http://你的本机IP:9191 --allow ls cat df ps dmesg journalctl systemctl free uptime
```

**Step 3: 使用 Claude 交互**

Agent 注册后，Claude 可以通过 Relay Server 向它发送命令：

```bash
# 查看已注册的 Agent
./bridge agent list

# 向 Agent 发送命令，等待结果
./bridge agent wait myhost-1 "free -h && df -h"

# 采集全套诊断
./bridge agent wait myhost-1 "__COLLECT__"
```

### 方案 C: 批量离线分析

完全不联网的工控机：

```bash
# 在工控机上运行（通过 U 盘拷入）
python3 relay_agent.py --collect > diagnostics.json
# 或
python3 relay_agent.py --collect --format text > diagnostics.txt

# 把 diagnostics.json 拷回本机，喂给 Claude 分析
```

## 文件说明

```
bridge-tool/
├── README.md                  # 本文件
├── relay_server.py           # Relay Server (本机运行)
├── relay_agent.py            # 工控机 Agent (单文件，零依赖)
├── ssh_bridge.sh             # SSH 桥接脚本 (无依赖)
├── bridge                     # Claude 统一 CLI 入口
└── diagnostics/
    └── full_diag.sh          # 全套诊断脚本 (支持SSH远程执行)
```

## 安全设计

| 层面 | 措施 |
|------|------|
| Agent 零持久化 | 不自动启动、不写系统文件、不注册服务 |
| 可审计 | 所有命令和结果都记录在 Relay Server 日志中 |
| 白名单模式 | `--allow` 参数限制可执行命令 |
| 只读优先 | 诊断脚本只执行只读操作 |
| 临时性 | Agent 进程停止后不留任何痕迹 |
| 网络控制 | Agent 可主动出站连接，无需开放工控机端口 |

## Claude 如何使用

当 Claude 在 Cowork 模式中运行时，它可以通过 bash 工具直接调用 `bridge` 命令：

```bash
# Claude 的内部调用示例：

# 1. 先做诊断
bridge ssh diagnose 192.168.1.100

# 2. 分析输出后，执行针对性检查
bridge ssh exec 192.168.1.100 "journalctl -u myapp -n 100 --no-pager"

# 3. 查看特定配置
bridge ssh exec 192.168.1.100 "cat /etc/myapp/config.yaml"

# 4. 收集日志供深入分析
bridge ssh collect 192.168.1.100 ./case-20260430-logs/
```

## 依赖

- 本机: Python 3.6+, bash, curl (已预装), ssh 客户端
- 工控机 (方案A): 仅需 sshd 运行
- 工控机 (方案B): Python 3.6+ (通常已预装在所有 Linux 发行版)
- 工控机 (方案C): Python 3.6+ 或 手动查看

## 快速验证

在本机测试 Relay Server 是否正常：

```bash
# 1. 启动
./bridge relay start

# 2. 健康检查
curl -s http://127.0.0.1:9191/api/health | python3 -m json.tool

# 3. 停止
./bridge relay stop
```
