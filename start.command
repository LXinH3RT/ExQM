#!/bin/bash
# 启动 ExQM：后台起服务 + 在浏览器里打开 GUI。
#
# 与 Windows 的 start.bat 对称：这个脚本只负责把 launcher.py 拉起来就退出，
# 不做任何轮询。等待和判定都在 launcher.py 里做（它等健康检查通过再开浏览器）。
#
# 必须保持 LF 换行。CRLF 会让 macOS 报
# `bad interpreter: /bin/bash^M`，双击直接失败。仓库的 .gitattributes
# 已经把 *.command 钉成 eol=lf，改成 CRLF 会被拦下。

cd "$(dirname "${BASH_SOURCE[0]:-$0}")" || exit 1

VENV_PY=".venv/bin/python"
NEED_MAJOR=3
NEED_MINOR=10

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

if [ ! -x "$VENV_PY" ]; then
    die "找不到 Python 运行环境：$(pwd)/$VENV_PY" \
        "" \
        "首次使用需要先建环境，在「终端」里执行：" \
        "  cd \"$(pwd)\"" \
        "  python3 -m venv .venv" \
        "  .venv/bin/python -m pip install -r apps/api/requirements.txt" \
        "  cd apps/web && pnpm install && pnpm build" \
        "" \
        "注意：系统自带的 python3 是 3.9，版本不够（见下）。"
fi

# 代码里用了 PEP 604 的 `int | None`，且不少位置会在导入时求值。
# 在 3.9 上表现为导入阶段抛 TypeError，看不出是版本问题，所以先自己查。
PYVER="$("$VENV_PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)"
PYMAJOR="${PYVER%%.*}"
PYMINOR="${PYVER#*.}"
if [ -z "$PYVER" ] \
   || [ "$PYMAJOR" -lt "$NEED_MAJOR" ] \
   || { [ "$PYMAJOR" -eq "$NEED_MAJOR" ] && [ "$PYMINOR" -lt "$NEED_MINOR" ]; }; then
    die "虚拟环境里的 Python 版本是 ${PYVER:-未知}，需要 ${NEED_MAJOR}.${NEED_MINOR} 或更高。" \
        "" \
        "系统自带的 python3 只有 3.9，代码用到了 3.10 才有的类型注解写法。" \
        "先装新版再用它重建虚拟环境：" \
        "  brew install python@3.12" \
        "  rm -rf .venv" \
        "  /opt/homebrew/bin/python3.12 -m venv .venv" \
        "  .venv/bin/python -m pip install -r apps/api/requirements.txt"
fi

# 前端产物是后端直接挂载的，缺了它页面会是一片空白。
# 这里先拦下，不让用户对着白屏猜是不是软件坏了。
if [ ! -f apps/web/dist/index.html ]; then
    die "前端还没构建，页面会打不开。请先执行：" \
        "" \
        "  cd \"$(pwd)/apps/web\"" \
        "  pnpm install && pnpm build"
fi

# 后台运行并脱离本终端：窗口关掉不会带走服务和浏览器。
nohup "$VENV_PY" launcher.py >/dev/null 2>&1 &
disown 2>/dev/null || true

exit 0
