#!/bin/bash
# 启动 ExQM：后台起服务 + 在浏览器里打开 GUI。
#
# 与 Windows 的 start.bat 对称：这个脚本只负责把 launcher.py 拉起来就
# 退出，不做任何轮询。等待、健康检查、开浏览器都在 launcher.py 里做。
#
# 必须保持 LF 换行。CRLF 会让 macOS 报
# `bad interpreter: /bin/bash^M`，双击直接失败。

cd "$(dirname "${BASH_SOURCE[0]:-$0}")" || exit 1
HERE=$(pwd -P)
PY="python/bin/python3"
LOG="$HERE/data/service.log"

# 一条报错信息要同时满足三件事，缺一件都会让人白折腾：
#   1. 说清「哪里不对」和「怎么办」，不能只说文件缺失；
#   2. 附上诊断信息——用户能截图发过来，不必自己猜着描述；
#   3. 按回车后**让窗口关掉**。Terminal 默认只在「shell 干净退出」时
#      关窗口，上一版这里用 `exit 1`，于是用户按了回车窗口还留着，
#      看起来像卡死。
die() {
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
    if [ -t 0 ]; then
        printf "  按回车键关闭…"
        read -r _
    fi
    exit 0
}

if [ ! -f launcher.py ]; then
    die "找不到 launcher.py，安装目录可能不完整。" \
        "请把整个压缩包重新解压一次，不要只把个别文件拖出来。"
fi

# 先补可执行位，**再**判断——顺序反了就等于没补。
# 上一版正是把 chmod 放在 `-x` 判断之后：文件明明都在，只是解压工具
# 没保留可执行位，判断先失败退出，那句 chmod 永远执行不到，于是
# 「重新解压整个压缩包」怎么试都是同一句提示。这个坑真踩过。
chmod +x "$PY" 2>/dev/null || true
chmod +x start.command 2>/dev/null || true

if [ ! -f "$PY" ]; then
    die "找不到内置的 Python 运行环境：$HERE/$PY" \
        "安装目录可能不完整，请重新解压整个压缩包。"
fi

# 从浏览器下载的 zip 解压后，每个文件都带 com.apple.quarantine。
# 不摘掉的话 Gatekeeper 会拒绝执行包内的 python3（界面表现为
# 「killed: 9」或「无法验证开发者」）。
xattr -dr com.apple.quarantine "$HERE" 2>/dev/null || true

# 真的跑一次，比看权限位可靠。下面这些情况权限位都正常，只有真执行
# 才暴露：芯片架构不匹配、签名失效、缺动态库、所在卷只读。
#
# 各分支的判据都来自真实报错文本，不要凭想象合并——尤其「架构不匹配」
# 与「目录不完整」是两件完全不同的事，混在一起会让用户反复重下同一个
# 包：包里明明是 arm64 的二进制，装到 Intel Mac 上永远跑不起来。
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
                "再重新双击 start.command。" ;;
        *"killed"*)
            die "包内的 Python 被系统终止（killed）。" \
                "通常是安全策略拦截，请把整个文件夹移到「文稿」或「桌面」再试。" ;;
        *"Permission denied"*|*"Operation not permitted"*)
            die "包内的 Python 没有执行权限，自动补权限也失败了。" \
                "如果文件夹还在 dmg 里、在只读卷上、或未从压缩包真正解出，" \
                "请先把它整个拷到「文稿」或「桌面」，再双击 start.command。" ;;
        *)
            # 走到这里说明二进制就在原地、却给不出已知的原因。
            # 此时**不能说「重新解压」**——文件是齐的，重解压解决不了，
            # 只会让用户白折腾几轮。如实报告，并给出可执行的下一步。
            die "内置的 Python 无法运行，原因不明：" \
                "$probe" \
                "请把上面这段「诊断信息」发给维护者。" ;;
    esac
fi

# 前端产物是后端直接挂载的，缺了它页面会是一片空白。
if [ ! -f apps/web/dist/index.html ]; then
    die "前端文件缺失，页面会打不开。" \
        "安装目录可能不完整，请重新解压整个压缩包。"
fi

# 供自动构建做回归测试：只跑检查、不真正启动。
# 没有这个开关，CI 就只能绕过 start.command 直接起 uvicorn，
# 于是这个脚本自身的错误永远测不出来——上一版就是这样漏出去的。
if [ "${EXQM_DRY_RUN:-}" = "1" ]; then
    echo "检查通过：Python $probe，目录 $HERE"
    exit 0
fi

# 后台运行并脱离本终端：窗口关掉不会带走服务和浏览器。
nohup "$PY" launcher.py >/dev/null 2>&1 &
disown 2>/dev/null || true

exit 0
