#!/bin/bash
# 启动 ExQM：后台起服务 + 在浏览器里打开 GUI。
#
# 与 Windows 的 start.bat 对称：这个脚本只负责把 launcher.py 拉起来就退出，
# 不做任何轮询。等待和判定都在 launcher.py 里做（它等健康检查通过再开浏览器）。
#
# 必须保持 LF 换行。CRLF 会让 macOS 报
# `bad interpreter: /bin/bash^M`，双击直接失败。仓库的 .gitattributes
# 已经把 *.command 钉成 eol=lf，改成 CRLF 会被拦下。

cd "$(dirname "$0")" || exit 1

VENV_PY=".venv/bin/python"

if [ ! -x "$VENV_PY" ]; then
    echo
    echo "  找不到 Python 运行环境："
    echo "    $(pwd)/$VENV_PY"
    echo
    echo "  首次使用需要先建环境，在「终端」里执行："
    echo "    cd \"$(pwd)\""
    echo "    python3 -m venv .venv"
    echo "    .venv/bin/python -m pip install -r apps/api/requirements.txt"
    echo "    cd apps/web && npm install && npm run build"
    echo
    exit 1
fi

if [ ! -f launcher.py ]; then
    echo
    echo "  找不到 launcher.py，安装目录可能不完整。"
    echo
    exit 1
fi

# 前端产物是后端直接挂载的，缺了它页面会是一片空白。
# 这里先提示一句，不让用户对着白屏猜。
if [ ! -f apps/web/dist/index.html ]; then
    echo
    echo "  前端还没构建，页面会打不开。请先执行："
    echo "    cd \"$(pwd)/apps/web\" && npm install && npm run build"
    echo
    exit 1
fi

# 后台运行并脱离本终端：窗口关掉不会带走服务和浏览器。
nohup "$VENV_PY" launcher.py >/dev/null 2>&1 &
disown 2>/dev/null || true

exit 0
