#!/bin/bash

cd "$(dirname "${BASH_SOURCE[0]:-$0}")" || exit 1
HERE=$(pwd -P)
PY="python/bin/python3"
LOG="$HERE/data/service.log"

say_err() {
    msg="$1"
    shift
    mkdir -p "$HERE/data" 2>/dev/null || true
    {
        echo
        echo "  $msg"
        for line in "$@"; do
            [ -n "$line" ] && echo "  $line"
        done
        echo
        echo "  诊断信息（反馈问题时请附上这一段）："
        echo "    目录    $HERE"
        echo "    系统    macOS $(sw_vers -productVersion 2>/dev/null) / $(uname -m)"
        echo "    启动器  $(ls -l "$PY" 2>&1)"
        echo "    前端    $(ls -l apps/web/dist/index.html 2>&1)"
        echo "    记录    $(date '+%Y-%m-%d %H:%M:%S')"
        echo
    } | tee -a "$LOG" 2>/dev/null
}

die() {
    msg="$1"
    shift
    say_err "$msg" "$@"
    if [ -t 0 ]; then
        printf "  按回车键关闭…"
        read -r _
    else
        show_dialog "$msg" "$@"
    fi
    exit 0
}

show_dialog() {
    msg="$1"
    shift
    local body="$msg"
    for line in "$@"; do
        [ -n "$line" ] && body="$body

$line"
    done
    body="$body

详细诊断已写入：
data/service.log"
    local esc
    esc=$(printf '%s' "$body" | sed 's/\\/\\\\/g; s/"/\\"/g')
    osascript -e "display dialog \"$esc\" buttons {\"好\"} default button 1 with title \"ExQM 启动失败\" with icon caution" >/dev/null 2>&1 || true
}

if [ ! -f launcher.py ]; then
    die "找不到 launcher.py，安装目录可能不完整。" \
        "请把整个压缩包重新解压一次，不要只把个别文件拖出来。"
fi

chmod +x "$PY" 2>/dev/null || true
chmod +x start.command 2>/dev/null || true

if [ ! -f "$PY" ]; then
    die "找不到内置的 Python 运行环境：$HERE/$PY" \
        "安装目录可能不完整，请重新解压整个压缩包。"
fi

xattr -dr com.apple.quarantine "$HERE" 2>/dev/null || true

if ! probe=$("$PY" -c 'import sys; print(sys.version.split()[0])' 2>&1); then
    case "$probe" in
        *"Bad CPU type"*|*"cannot execute binary file"*|*"Exec format error"*)
            die "内置的 Python 与这台 Mac 的芯片不匹配，跑不起来。" \
                "这台机器是 $(uname -m) 架构。" \
                "Apple 芯片（M1/M2/M3/M4）请下载 macos-arm64 版；" \
                "Intel 芯片请下载 macos-x64 版。" ;;
        *"cannot be opened"*|*"not verified"*|*"identified developer"*|*"Gatekeeper"*)
            die "系统（Gatekeeper）阻止了包内的 Python 运行。" \
                "打开「系统设置 → 隐私与安全性」，在底部点「仍要打开」，" \
                "再重新双击 ExQM。" ;;
        *"killed"*)
            die "包内的 Python 被系统终止（killed）。" \
                "通常是安全策略拦截，请把整个文件夹移到「文稿」或「桌面」再试。" ;;
        *"Permission denied"*|*"Operation not permitted"*)
            die "包内的 Python 没有执行权限，自动补权限也失败了。" \
                "如果文件夹还在 dmg 里、在只读卷上、或未从压缩包真正解出，" \
                "请先把它整个拷到「文稿」或「桌面」，再双击 ExQM。" ;;
        *)
            die "内置的 Python 无法运行，原因不明：" \
                "$probe" \
                "请把上面这段「诊断信息」发给维护者。" ;;
    esac
fi

if [ ! -f apps/web/dist/index.html ]; then
    die "前端文件缺失，页面会打不开。" \
        "安装目录可能不完整，请重新解压整个压缩包。"
fi

if [ "${EXQM_DRY_RUN:-}" = "1" ]; then
    echo "检查通过：Python $probe，目录 $HERE"
    exit 0
fi

nohup "$PY" launcher.py >/dev/null 2>&1 &
disown 2>/dev/null || true

exit 0
