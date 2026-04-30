# 实战案例：power-scada 服务异常排查

## 背景

- 客户：某变电站
- 工控机：Debian 11，IP 192.168.1.200
- 应用：power-scada-v3.2（功率数据采集服务）
- 故障：运维中心显示该站数据中断 2 小时
- 连接方式：Agent 模式（工控机允许临时运行脚本）

---

## Step 1：部署 Agent

运维工程师到现场，U 盘把 `relay_agent.py` 拷到工控机 `/tmp/`，然后运行：

```bash
# 工控机上
python3 /tmp/relay_agent.py --connect http://运维笔记本IP:9191
```

输出：
```
[agent] 正在注册到 Relay Server: http://10.0.0.5:9191
[agent] 注册成功: {'agent_id': 'substation-03', 'status': 'registered'}
[agent] 开始轮询命令 (间隔 2s)...
```

---

## Step 2：Claude 开始排查

运维工程师回到笔记本，告诉我：
> "substation-03 的 power-scada 服务挂了，帮我排查"

我开始逐步诊断：

### 第 1 轮：摸清系统状态

```bash
./bridge agent wait substation-03 "uptime && free -h && df -h"
```

返回结果：
```
12:34:56 up 87 days,  1:23,  1 user,  load average: 8.52, 7.91, 6.33
内存: total 16G, used 15.2G, free 128M, buff/cache 672M
磁盘: /dev/sda1  50G  38G  9.3G  81% /
      /dev/sda2  200G 185G 4.2G  98% /data
```

我的分析：
> 问题很明显：
> 1. 内存基本耗尽（16G 用了 15.2G）
> 2. `/data` 分区 98% 满了，只剩 4.2G
> 3. 负载偏高（8.52），和 87 天未重启也有关
>
> 下一步我看看是谁在吃内存和磁盘。

### 第 2 轮：定位元凶

```bash
./bridge agent wait substation-03 "ps aux --sort=-%mem | head -15"
```

返回结果：
```
root  1234 45.2 11.3  ... power-scada --collector
root  1235 42.1 10.8  ... power-scada --processor
root  2891  8.3  5.2  ... /usr/bin/mysqld
root  3456  5.1  3.8  ... python3 /opt/scada/log_rotate.py  ← 僵死进程，启动于 3 天前
```

```bash
./bridge agent wait substation-03 "du -sh /data/logs/* | sort -rh | head -10"
```

返回结果：
```
48G  /data/logs/scada_debug.log      ← 一个日志文件 48G！
12G  /data/logs/scada_error.log
8.3G /data/logs/mysql/
2.1G /data/logs/scada_access.log
```

我的分析：
> 根因找到了：
> - `scada_debug.log` 膨胀到 48G，吃光了 /data 分区
> - `log_rotate.py` 进程僵死了（3 天前启动），没能正常轮转日志
> - power-scada 主进程因为磁盘满，写日志失败，触发保护性退出
>
> 修复方案分三步。

### 第 3 轮：确认后再动手

我先确认服务当前状态：

```bash
./bridge agent wait substation-03 "systemctl status power-scada --no-pager -l"
```

返回结果：
```
power-scada.service - Power SCADA Data Collector
  Active: failed (Result: exit-code) since 2h ago
  Process: 1234 ExecStart=/opt/scada/bin/power-scada (code=exited, status=1/FAILURE)
  Main PID: 1234 (code=exited, status=1/FAILURE)
  Status: "FATAL: No space left on device - cannot write to /data/logs/"
```

完全吻合。我把分析结果告诉运维工程师：

```
┌─────────────────────────────────────────────────────┐
│  Claude 诊断结论                                     │
├─────────────────────────────────────────────────────┤
│  根因：log_rotate.py 僵死 → scada_debug.log 膨胀到   │
│  48G → /data 分区满 → power-scada 写日志失败退出     │
│                                                     │
│  修复步骤（按顺序）：                                │
│  ① 杀掉僵死的 log_rotate.py 进程                    │
│  ② 压缩并截断 48G 的 debug 日志                     │
│  ③ 重启 power-scada 服务                            │
│  ④ 修复 log_rotate 定时任务                         │
└─────────────────────────────────────────────────────┘
```

---

## Step 3：运维工程师执行修复

经过客户审批，执行修复命令：

```bash
# ① 杀僵死进程
./bridge agent wait substation-03 "kill -9 3456"

# ② 压缩旧日志
./bridge agent wait substation-03 "gzip /data/logs/scada_debug.log && mv /data/logs/scada_debug.log.gz /data/archive/"

# ③ 重启服务
./bridge agent wait substation-03 "systemctl restart power-scada"

# ④ 确认恢复
./bridge agent wait substation-03 "systemctl status power-scada --no-pager -l && df -h /data"
```

返回：
```
Active: active (running) since ...
/dev/sda2  200G 137G 52G  73% /data    ← 从 98% 降到 73%
```

故障解决，数据恢复上传。

---

## 关键点总结

| 环节 | 谁做的 | 用到的能力 |
|------|--------|-----------|
| 工控机部署 Agent | 运维工程师 | U 盘拷贝 + 一行命令 |
| 系统状态采集 | Claude 调用 bridge | `ps`, `df`, `du`, `systemctl` |
| 根因分析 | Claude | 关联日志膨胀 + 进程僵死 + 磁盘满 → 服务退出 |
| 执行修复 | 运维工程师确认后 | `kill`, `gzip`, `systemctl restart` |
| 全程记录 | Relay Server 日志 | 审计追溯 |
