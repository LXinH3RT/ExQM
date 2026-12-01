#!/bin/bash
# 启动 ExQM：后台起服务 + 在浏览器里打开 GUI。
#
# 与 Windows 的 start.bat 对称：这个脚本只负责把 launcher.py 拉起来就
# 退出，不做任何轮询。等待、健康检查、开浏览器都在 launcher.py 里做。
#
# 必须保持 LF 换行。CRLF 会让 macOS 报
# `bad interpreter: /bin/bash^M`，双击直接失败。

cd "$(dirname "${BASH_SOURCE[0]:-$0}")" || exit 1

PY="python/bin/python3"

die() {
    echo
    echo "  $1"
    shift
    for line in "$@"; do echo "  $line"; done
    echo
    # 双击运行时窗口会立刻关掉，看不到提示。用 read 停一下（非交互时静默跳过）。
    if [ -t 0 ]; then
        printf "  按回车键关闭…"
        read -r _
    fi
    exit 1
}

if [ ! -f launcher.py ]; then
    die "找不到 launcher.py，安装目录可能不完整。"
fi

if [ ! -x "$PY" ]; then
    die "找不到内置的 Python 运行环境：$(pwd)/$PY" \
        "" \
        "安装目录可能不完整，请重新解压整个压缩包。"
fi

# 前端产物是后端直接挂载的，缺了它页面会是一片空白。
if [ ! -f apps/web/dist/index.html ]; then
    die "前端文件缺失，页面会打不开。" \
        "安装目录可能不完整，请重新解压整个压缩包。"
fi

# 解压工具不一定保留可执行位（尤其经过某些中转）。这里补一次，
# 失败也不致命——下面的检查会用自己的报错兜住。
chmod +x "$PY" 2>/dev/null || true

# 后台运行并脱离本终端：窗口关掉不会带走服务和浏览器。
nohup "$PY" launcher.py >/dev/null 2>&1 &
disown 2>/dev/null || true

exit 0
