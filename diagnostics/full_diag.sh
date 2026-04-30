#!/usr/bin/env bash
# ╔══════════════════════════════════════════════════════════════════╗
# ║          工控机全套诊断脚本 (full_diag.sh)                        ║
# ║   适配 Debian / CentOS / Ubuntu                                  ║
# ║   纯只读操作，不修改任何系统配置                                    ║
# ╚══════════════════════════════════════════════════════════════════╝
# 用途:
#   - Relay Server 通过 SSH 推送执行
#   - 或直接在工控机上运行: bash full_diag.sh
# 输出: JSON 格式 (方便机器解析) 或 彩色文本 (方便人阅读)

set -o pipefail

OUTPUT_FORMAT="${1:-text}"  # text 或 json
TIMESTAMP=$(date -u '+%Y-%m-%dT%H:%M:%SZ')

safe_cmd() {
    # 安全执行命令，捕获输出
    local desc="$1"
    shift
    local output
    output=$("$@" 2>&1) || true
    if [[ "$OUTPUT_FORMAT" == "json" ]]; then
        # JSON 转义
        echo -n "\"$desc\": \""
        echo -n "$output" | sed 's/\\/\\\\/g; s/"/\\"/g' | tr '\n' ' '
        echo -n "\""
    else
        echo ""
        echo "══════════════════════════════════════════════"
        echo "  [$desc]"
        echo "══════════════════════════════════════════════"
        echo "$output"
    fi
}

# 检测发行版
detect_os() {
    if [ -f /etc/os-release ]; then
        . /etc/os-release
        echo "${ID:-unknown} ${VERSION_ID:-unknown}"
    elif [ -f /etc/redhat-release ]; then
        echo "centos $(cat /etc/redhat-release 2>/dev/null)"
    else
        echo "unknown"
    fi
}

OS_INFO=$(detect_os)

if [[ "$OUTPUT_FORMAT" == "json" ]]; then
    echo "{"
    echo "  \"timestamp\": \"$TIMESTAMP\","
    echo "  \"hostname\": \"$(hostname)\","
    echo "  \"os_detected\": \"$OS_INFO\","

    # 系统
    echo -n "  "; safe_cmd "uname" uname -a; echo ","
    echo -n "  "; safe_cmd "uptime" uptime; echo ","
    echo -n "  "; safe_cmd "loadavg" cat /proc/loadavg; echo ","

    # CPU
    echo -n "  "; safe_cmd "cpu_info" sh -c "lscpu 2>/dev/null || cat /proc/cpuinfo 2>/dev/null | head -40"; echo ","

    # 内存
    echo -n "  "; safe_cmd "memory" free -h; echo ","
    echo -n "  "; safe_cmd "meminfo_top" cat /proc/meminfo 2>/dev/null | head -20; echo ","

    # 磁盘
    echo -n "  "; safe_cmd "disk_usage" df -h; echo ","
    echo -n "  "; safe_cmd "disk_inodes" sh -c "df -i 2>/dev/null | head -30"; echo ","
    echo -n "  "; safe_cmd "block_devices" sh -c "lsblk 2>/dev/null || fdisk -l 2>/dev/null | head -20"; echo ","

    # 网络
    echo -n "  "; safe_cmd "ip_addresses" sh -c "ip addr 2>/dev/null || ifconfig 2>/dev/null"; echo ","
    echo -n "  "; safe_cmd "routes" sh -c "ip route 2>/dev/null || route -n 2>/dev/null"; echo ","
    echo -n "  "; safe_cmd "listening_ports" sh -c "ss -tlnp 2>/dev/null || netstat -tlnp 2>/dev/null"; echo ","
    echo -n "  "; safe_cmd "dns_config" cat /etc/resolv.conf; echo ","

    # 进程
    echo -n "  "; safe_cmd "top_processes" sh -c "ps aux --sort=-%mem 2>/dev/null | head -30 || top -b -n1 2>/dev/null | head -30"; echo ","

    # 服务
    echo -n "  "; safe_cmd "failed_services" sh -c "systemctl list-units --state=failed 2>/dev/null || echo 'systemctl N/A'"; echo ","

    # 内核
    echo -n "  "; safe_cmd "kernel_modules" sh -c "lsmod 2>/dev/null | head -30"; echo ","

    # 日志
    echo -n "  "; safe_cmd "dmesg_tail" sh -c "dmesg 2>/dev/null | tail -50"; echo ","
    echo -n "  "; safe_cmd "journalctl_tail" sh -c "journalctl -n 50 --no-pager 2>/dev/null || echo 'journalctl N/A'"; echo ","

    # 内核参数
    echo -n "  "; safe_cmd "sysctl_security" sh -c "sysctl kernel.randomize_va_space kernel.panic_on_oops 2>/dev/null || echo 'N/A'"; echo ","

    # 磁盘 SMART
    echo -n "  "; safe_cmd "disk_smart_summary" sh -c "for d in /dev/sd? /dev/nvme?; do [ -e \$d ] && smartctl -H \$d 2>/dev/null; done || echo 'smartctl N/A'"; echo ""

    echo "}"
else
    echo ""
    echo "╔══════════════════════════════════════════════════════════════╗"
    echo "║           工控机全套诊断报告                                  ║"
    echo "╠══════════════════════════════════════════════════════════════╣"
    echo "║  主机: $(hostname)"
    echo "║  系统: $OS_INFO"
    echo "║  时间: $TIMESTAMP"
    echo "╚══════════════════════════════════════════════════════════════╝"

    safe_cmd "系统信息" uname -a
    safe_cmd "运行时间" uptime
    safe_cmd "系统负载" cat /proc/loadavg

    safe_cmd "CPU 信息" sh -c "lscpu 2>/dev/null || cat /proc/cpuinfo 2>/dev/null | head -40"

    safe_cmd "内存使用" free -h
    safe_cmd "内存详情" sh -c "cat /proc/meminfo 2>/dev/null | head -20"

    safe_cmd "磁盘使用" df -h
    safe_cmd "Inode 使用" sh -c "df -i 2>/dev/null | head -30"
    safe_cmd "块设备" sh -c "lsblk 2>/dev/null || fdisk -l 2>/dev/null | head -20"

    safe_cmd "网络接口" sh -c "ip addr 2>/dev/null || ifconfig 2>/dev/null"
    safe_cmd "路由表" sh -c "ip route 2>/dev/null || route -n 2>/dev/null"
    safe_cmd "监听端口" sh -c "ss -tlnp 2>/dev/null || netstat -tlnp 2>/dev/null"
    safe_cmd "DNS 配置" cat /etc/resolv.conf

    safe_cmd "高内存进程" sh -c "ps aux --sort=-%mem 2>/dev/null | head -30 || top -b -n1 2>/dev/null | head -30"
    safe_cmd "失败服务" sh -c "systemctl list-units --state=failed 2>/dev/null || echo 'systemctl 不可用'"

    safe_cmd "内核模块" sh -c "lsmod 2>/dev/null | head -30"

    safe_cmd "dmesg (最近50行)" sh -c "dmesg 2>/dev/null | tail -50"
    safe_cmd "journalctl (最近50行)" sh -c "journalctl -n 50 --no-pager 2>/dev/null || echo 'journalctl 不可用'"

    safe_cmd "安全参数" sh -c "sysctl kernel.randomize_va_space kernel.panic_on_oops 2>/dev/null || echo 'N/A'"

    safe_cmd "磁盘健康(SMART)" sh -c "for d in /dev/sd? /dev/nvme?; do [ -e \$d ] && smartctl -H \$d 2>/dev/null; done || echo 'smartctl 不可用'"

    echo ""
    echo "══════════════════════════════════════════════════════════════"
    echo "  诊断完成 (只读操作，未修改任何系统配置)"
    echo "══════════════════════════════════════════════════════════════"
fi
