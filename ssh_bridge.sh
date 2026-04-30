#!/usr/bin/env bash
# ╔══════════════════════════════════════════════════════════════════╗
# ║              SSH Bridge - 零安装 SSH 桥接工具                     ║
# ║   用途: 通过 SSH 连接工控机，执行命令/收集诊断，无需安装任何软件     ║
# ╚══════════════════════════════════════════════════════════════════╝
#
# 用法:
#   source ssh_bridge.sh                           # 加载函数
#   br_connect <host> [user] [port] [key]          # 建立连接配置
#   br_exec "command"                              # 执行命令
#   br_diagnose                                    # 全套诊断
#   br_collect_logs                                # 收集日志
#   br_upload <local> <remote>                     # 上传文件
#   br_download <remote> <local>                   # 下载文件
#   br_disconnect                                  # 断开(清除配置)
#
# 也可以直接一次性使用:
#   ./ssh_bridge.sh exec <host> "<command>" [user] [port]
#   ./ssh_bridge.sh diagnose <host> [user] [port]
#   ./ssh_bridge.sh collect <host> [user] [port]
#   ./ssh_bridge.sh upload <host> <local> <remote> [user] [port]
#   ./ssh_bridge.sh download <host> <remote> <local> [user] [port]

set -o pipefail

# ── 默认配置 ──────────────────────────────────────────────
BR_HOST="${BR_HOST:-}"
BR_USER="${BR_USER:-root}"
BR_PORT="${BR_PORT:-22}"
BR_KEY="${BR_KEY:-}"
BR_PASSWORD="${BR_PASSWORD:-}"
BR_TIMEOUT="${BR_TIMEOUT:-30}"

# ── SSH 基础选项 ──────────────────────────────────────────
_br_ssh_opts() {
    local opts=(
        -o StrictHostKeyChecking=accept-new
        -o ConnectTimeout=10
        -o ServerAliveInterval=30
        -o LogLevel=ERROR
        -p "${BR_PORT}"
    )
    if [[ -n "${BR_KEY}" ]]; then
        opts+=(-i "${BR_KEY}" -o BatchMode=yes)
    else
        opts+=(-o BatchMode=no -o PreferredAuthentications=password,keyboard-interactive,publickey)
    fi
    echo "${opts[@]}"
}

# ── SSH 包装器 ────────────────────────────────────────────
_br_ssh() {
    local cmd="$1"
    local timeout="${2:-${BR_TIMEOUT}}"
    if [[ -n "${BR_PASSWORD}" && -z "${BR_KEY}" ]]; then
        sshpass -p "${BR_PASSWORD}" ssh $(_br_ssh_opts) "${BR_USER}@${BR_HOST}" "$cmd" 2>&1
    else
        timeout "${timeout}" ssh $(_br_ssh_opts) "${BR_USER}@${BR_HOST}" "$cmd" 2>&1
    fi
}

# ── SCP 包装器 ────────────────────────────────────────────
_br_scp_upload() {
    local local_file="$1"
    local remote_path="$2"
    if [[ -n "${BR_PASSWORD}" && -z "${BR_KEY}" ]]; then
        sshpass -p "${BR_PASSWORD}" scp -P "${BR_PORT}" $(_br_ssh_opts) "$local_file" "${BR_USER}@${BR_HOST}:${remote_path}"
    else
        scp -P "${BR_PORT}" $(_br_ssh_opts) "$local_file" "${BR_USER}@${BR_HOST}:${remote_path}"
    fi
}

_br_scp_download() {
    local remote_path="$1"
    local local_file="$2"
    if [[ -n "${BR_PASSWORD}" && -z "${BR_KEY}" ]]; then
        sshpass -p "${BR_PASSWORD}" scp -P "${BR_PORT}" $(_br_ssh_opts) "${BR_USER}@${BR_HOST}:${remote_path}" "$local_file"
    else
        scp -P "${BR_PORT}" $(_br_ssh_opts) "${BR_USER}@${BR_HOST}:${remote_path}" "$local_file"
    fi
}

# ── 公共函数 ──────────────────────────────────────────────

# 建立连接配置
br_connect() {
    BR_HOST="${1:?Usage: br_connect <host> [user] [port] [ssh_key_path]}"
    BR_USER="${2:-root}"
    BR_PORT="${3:-22}"
    BR_KEY="${4:-}"

    echo "── SSH Bridge 已配置 ──"
    echo "  主机: ${BR_USER}@${BR_HOST}:${BR_PORT}"
    [[ -n "${BR_KEY}" ]] && echo "  密钥: ${BR_KEY}"
    [[ -n "${BR_PASSWORD}" ]] && echo "  认证: 密码"

    # 测试连接
    echo -n "  测试连接... "
    local test_result
    test_result=$(_br_ssh "echo OK" 10 2>/dev/null)
    if [[ "$test_result" == "OK" ]]; then
        echo "成功 ✓"
    else
        echo "失败 ✗"
        echo "  错误: ${test_result}"
        return 1
    fi
}

# 执行命令
br_exec() {
    local cmd="${1:?Usage: br_exec <command>}"
    if [[ -z "${BR_HOST}" ]]; then
        echo "错误: 未配置连接，请先运行 br_connect"
        return 1
    fi
    _br_ssh "$cmd" "${BR_TIMEOUT}"
}

# 全套诊断
br_diagnose() {
    if [[ -z "${BR_HOST}" ]]; then
        echo "错误: 未配置连接，请先运行 br_connect"
        return 1
    fi

    echo "═══════════════════════════════════════"
    echo "  工控机诊断: ${BR_USER}@${BR_HOST}"
    echo "  时间: $(date '+%Y-%m-%d %H:%M:%S')"
    echo "═══════════════════════════════════════"

    local checks=(
        "system:uname -a"
        "system:cat /etc/os-release 2>/dev/null || cat /etc/issue"
        "system:uptime"
        "system:cat /proc/loadavg"
        "cpu:lscpu 2>/dev/null || cat /proc/cpuinfo | head -30"
        "memory:free -h"
        "memory:cat /proc/meminfo | head -20"
        "disk:df -h"
        "disk:df -i | head -30"
        "disk:lsblk 2>/dev/null || fdisk -l 2>/dev/null | head -20"
        "network:ip addr 2>/dev/null || ifconfig"
        "network:ip route 2>/dev/null || route -n"
        "network:ss -tlnp 2>/dev/null || netstat -tlnp"
        "processes:ps aux --sort=-%mem | head -30"
        "processes:systemctl list-units --state=failed 2>/dev/null || echo 'systemctl N/A'"
        "logs_dmesg:dmesg | tail -50"
        "logs_journal:journalctl -n 50 --no-pager 2>/dev/null || echo 'journalctl N/A'"
        "kernel_modules:lsmod | head -30"
    )

    for check in "${checks[@]}"; do
        local category="${check%%:*}"
        local command="${check#*:}"
        echo ""
        echo "── [${category}] ─────────────────────"
        _br_ssh "$command" 15 2>/dev/null || echo "(命令执行失败)"
    done
    echo ""
    echo "═══════════════════════════════════════"
    echo "  诊断完成"
    echo "═══════════════════════════════════════"
}

# 收集日志文件
br_collect_logs() {
    if [[ -z "${BR_HOST}" ]]; then
        echo "错误: 未配置连接，请先运行 br_connect"
        return 1
    fi

    local output_dir="${1:-./logs-${BR_HOST}-$(date +%Y%m%d_%H%M%S)}"
    mkdir -p "${output_dir}"

    echo "收集日志到: ${output_dir}"

    # 先获取日志文件列表
    local log_files
    log_files=$(_br_ssh "find /var/log -type f -name '*.log' -o -name 'syslog' -o -name 'messages' -o -name 'dmesg' 2>/dev/null | head -20" 10)

    for f in $log_files; do
        local fname
        fname=$(basename "$f")
        echo "  下载: ${f} → ${output_dir}/${fname}"
        _br_scp_download "$f" "${output_dir}/${fname}" 2>/dev/null || echo "  跳过(可能权限不足)"
    done

    # 额外保存 dmesg 和 journalctl
    _br_ssh "dmesg > /tmp/_br_dmesg.log 2>/dev/null" 10
    _br_scp_download "/tmp/_br_dmesg.log" "${output_dir}/dmesg.log" 2>/dev/null

    _br_ssh "journalctl --no-pager > /tmp/_br_journal.log 2>/dev/null" 15
    _br_scp_download "/tmp/_br_journal.log" "${output_dir}/journal.log" 2>/dev/null

    echo "日志收集完成: ${output_dir}"
}

# 上传文件
br_upload() {
    local local_file="${1:?Usage: br_upload <local_path> <remote_path>}"
    local remote_path="${2:?Usage: br_upload <local_path> <remote_path>}"
    if [[ -z "${BR_HOST}" ]]; then
        echo "错误: 未配置连接，请先运行 br_connect"
        return 1
    fi
    _br_scp_upload "$local_file" "$remote_path"
}

# 下载文件
br_download() {
    local remote_path="${1:?Usage: br_download <remote_path> <local_path>}"
    local local_file="${2:?Usage: br_download <remote_path> <local_path>}"
    if [[ -z "${BR_HOST}" ]]; then
        echo "错误: 未配置连接，请先运行 br_connect"
        return 1
    fi
    _br_scp_download "$remote_path" "$local_file"
}

# 断开连接
br_disconnect() {
    echo "已断开: ${BR_USER}@${BR_HOST}"
    unset BR_HOST BR_USER BR_PORT BR_KEY BR_PASSWORD
}

# ── CLI 一次性模式 ────────────────────────────────────────

_br_cli_usage() {
    cat << EOF
用法: ./ssh_bridge.sh <命令> <参数...>

命令:
  exec <host> <command> [user] [port]
      在远程主机上执行命令

  diagnose <host> [user] [port]
      对远程主机运行全套诊断

  collect <host> [output_dir] [user] [port]
      收集远程主机日志文件到本地

  upload <host> <local> <remote> [user] [port]
      上传文件到远程主机

  download <host> <remote> <local> [user] [port]
      从远程主机下载文件

  test <host> [user] [port]
      测试 SSH 连接是否正常

选项:
  -k <key>    指定 SSH 私钥路径
  -p <pass>   指定 SSH 密码 (需要 sshpass)

示例:
  ./ssh_bridge.sh exec 192.168.1.100 "df -h"
  ./ssh_bridge.sh diagnose 192.168.1.100 admin 2222
  ./ssh_bridge.sh collect 192.168.1.100 ./logs/
  ./ssh_bridge.sh exec 192.168.1.100 "systemctl status myapp" -k ~/.ssh/customer_key
EOF
}

_br_cli() {
    local cmd="${1:-}"
    shift || true

    # 解析全局选项
    while [[ $# -gt 0 ]]; do
        case "$1" in
            -k) BR_KEY="$2"; shift 2 ;;
            -p) BR_PASSWORD="$2"; shift 2 ;;
            *) break ;;
        esac
    done

    case "$cmd" in
        exec)
            BR_HOST="${1:?缺少 host}"; shift
            local rcmd="${1:?缺少 command}"; shift
            BR_USER="${1:-root}"; BR_PORT="${2:-22}"
            _br_ssh "$rcmd"
            ;;
        diagnose)
            BR_HOST="${1:?缺少 host}"; shift
            BR_USER="${1:-root}"; BR_PORT="${2:-22}"
            br_diagnose
            ;;
        collect)
            BR_HOST="${1:?缺少 host}"; shift
            local dir="${1:-./logs-${BR_HOST}}"; shift
            BR_USER="${1:-root}"; BR_PORT="${2:-22}"
            br_collect_logs "$dir"
            ;;
        upload)
            BR_HOST="${1:?缺少 host}"; shift
            local lf="${1:?缺少 local_path}"; shift
            local rf="${1:?缺少 remote_path}"; shift
            BR_USER="${1:-root}"; BR_PORT="${2:-22}"
            _br_scp_upload "$lf" "$rf"
            ;;
        download)
            BR_HOST="${1:?缺少 host}"; shift
            local rf="${1:?缺少 remote_path}"; shift
            local lf="${1:?缺少 local_path}"; shift
            BR_USER="${1:-root}"; BR_PORT="${2:-22}"
            _br_scp_download "$rf" "$lf"
            ;;
        test)
            BR_HOST="${1:?缺少 host}"; shift
            BR_USER="${1:-root}"; BR_PORT="${2:-22}"
            echo -n "测试 ${BR_USER}@${BR_HOST}:${BR_PORT} ... "
            if _br_ssh "echo OK" 10 2>/dev/null | grep -q OK; then
                echo "连接成功 ✓"
            else
                echo "连接失败 ✗"
                return 1
            fi
            ;;
        *)
            _br_cli_usage
            ;;
    esac
}

# 如果直接执行脚本（非 source），进入 CLI 模式
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    _br_cli "$@"
fi
