#!/bin/bash
# 在一台真实的 Mac 上验证发布包能否正常跑起来。
#
# 为什么需要这个脚本：v1.0.1 的 macOS 包在真机上双击直接失败。当时 CI 的
# 冒烟测试是**自己起 uvicorn** 的，完全绕过了 start.command，所以那个 bug
# 一路走到了用户手上。
#
# 现在职责这样分：
#   scripts/verify_package.py  验证「用户的启动入口能通过检查」（干跑）
#   本脚本                      验证「包内运行时真的完整」（起真服务）
#
# 本步**不经 launcher.py 起服务**，直接用包内解释器跑 uvicorn：launcher 会
# 尝试打开浏览器，而 CI runner 没有图形会话，那一步会白等甚至卡住，与本步
# 要验证的东西（解释器、依赖、前端产物、KaTeX）无关。入口的正确性由
# verify_package.py 用 EXQM_DRY_RUN 覆盖。
#
# 用法（在 Mac 上）：
#     chmod +x scripts/verify_on_mac.sh
#     ./scripts/verify_on_mac.sh ~/Downloads/ExQM-1.0.2-macos-arm64.zip

set -u

ZIP="${1:-}"
if [ -z "$ZIP" ] || [ ! -f "$ZIP" ]; then
    echo "用法：$0 <发布包.zip>"
    exit 2
fi

PASS=0
FAIL=0
ok()  { echo "  ✅ $1"; PASS=$((PASS+1)); }
bad() { echo "  ❌ $1"; FAIL=$((FAIL+1)); }

echo "机器：$(uname -m)  macOS $(sw_vers -productVersion 2>/dev/null)"

WORK=$(mktemp -d "${TMPDIR:-/tmp}/exqm-macverify-XXXXXX")
cleanup() {
    [ -n "${SVC:-}" ] && kill "$SVC" 2>/dev/null
    rm -rf "$WORK"
}
trap cleanup EXIT

# ---------------------------------------------------------------- 解压
echo
echo "1) 用系统的解压工具解压（与用户双击的行为一致）"
if ! ditto -x -k "$ZIP" "$WORK" 2>/dev/null; then
    unzip -q "$ZIP" -d "$WORK" || { echo "  ❌ 解压失败"; exit 1; }
fi

# **不能取「第一个目录」**：ditto/unzip 可能在顶层多造一个 `__MACOSX`，
# 顺序还不固定，取错了会在后面一路报「找不到文件」，指向莫名其妙的位置。
# 用 VERSION 文件定位，并且明确排除 __MACOSX。
PKG=$(find "$WORK" -maxdepth 2 -name VERSION -not -path '*__MACOSX*' \
      -exec dirname {} \; 2>/dev/null | head -1)
if [ -z "$PKG" ] || [ ! -f "$PKG/VERSION" ]; then
    echo "  ❌ 解压后找不到含 VERSION 的目录。解压结果："
    ls -la "$WORK"
    exit 1
fi
echo "  包目录：$(basename "$PKG")"

# ---------------------------------------------------------------- 权限位
echo
echo "2) 解压后的权限位"
for f in python/bin/python3 start.command; do
    if [ -x "$PKG/$f" ]; then
        ok "$f 可执行"
    else
        # 这正是 v1.0.1 的失败点：文件在、但不可执行
        bad "$f 不可执行（$(ls -l "$PKG/$f" 2>/dev/null | awk '{print $1}')）"
    fi
done

# ---------------------------------------------------------------- 自愈
echo
echo "3) 抹掉可执行位后启动脚本能否自愈（模拟最坏解压器）"
chmod 644 "$PKG/python/bin/python3" "$PKG/start.command" 2>/dev/null
out=$(cd "$PKG" && EXQM_DRY_RUN=1 ./start.command 2>&1)
rc=$?
if [ $rc -eq 0 ] && echo "$out" | grep -q "检查通过"; then
    ok "自愈成功"
else
    bad "自愈失败（rc=$rc）"
    echo "$out" | sed 's/^/      /'
fi

# ---------------------------------------------------------------- 真服务
echo
echo "4) 起真服务，确认页面资源可取"
rm -f "$PKG/data/tiku.db" "$PKG/data/tiku.db-wal" "$PKG/data/tiku.db-shm"
# 随机高位端口，避免和 runner 上别的东西撞
PORT=$(( 18000 + RANDOM % 2000 ))
TIKU_DATA_DIR="$PKG/data" TIKU_ASSETS_DIR="$PKG/assets" \
TIKU_NO_UPDATE_CHECK=1 \
    "$PKG/python/bin/python3" -m uvicorn app.main:app \
    --app-dir "$PKG/apps/api" --host 127.0.0.1 --port "$PORT" \
    > "$WORK/svc.log" 2>&1 &
SVC=$!

ready=0
for _ in $(seq 1 80); do
    if curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
        ready=1; break
    fi
    sleep 0.25
done

if [ $ready -eq 1 ]; then
    ok "健康检查通过"
else
    bad "服务没起来"
    echo "      ---- 服务日志（尾部） ----"
    tail -30 "$WORK/svc.log" 2>/dev/null | sed 's/^/      /'
fi

if [ $ready -eq 1 ]; then
    home=$(curl -fsS "http://127.0.0.1:$PORT/" 2>/dev/null)
    # **只看首页 200 会把空壳误判成成功**：必须看到 /assets/ 引用
    if echo "$home" | grep -q '/assets/'; then
        ok "首页引用了 /assets/"
    else
        bad "首页里没有 /assets/ 引用（前端没挂上）"
        echo "$home" | head -5 | sed 's/^/      /'
    fi

    js=$(echo "$home" | sed -n 's#.*src="\(/assets/index-[^"]*\.js\)".*#\1#p' | head -1)
    if [ -n "$js" ] && curl -fsS "http://127.0.0.1:$PORT$js" >/dev/null 2>&1; then
        ok "JS 能取到：$js"
    else
        bad "JS 取不到（$js）"
    fi

    ver=$(curl -fsS "http://127.0.0.1:$PORT/api/version" 2>/dev/null)
    if echo "$ver" | grep -q '"packaged":true'; then
        ok "packaged=true"
    else
        bad "packaged 不是 true：$ver"
    fi
    if echo "$ver" | grep -q '"platform":"macos-'; then
        ok "平台标签正确"
    else
        bad "平台标签异常：$ver"
    fi

    stats=$(curl -fsS "http://127.0.0.1:$PORT/api/stats" 2>/dev/null)
    if echo "$stats" | grep -q '"questions":0'; then
        ok "空库已自动重建（questions=0）"
    else
        bad "题库不是空的：$stats"
    fi
fi

kill "$SVC" 2>/dev/null
wait "$SVC" 2>/dev/null
SVC=

# ---------------------------------------------------------------- 依赖
echo
echo "5) 原生依赖"
if "$PKG/python/bin/python3" -c "import fitz, uvicorn, fastapi" >/dev/null 2>&1; then
    ok "fitz / uvicorn / fastapi 均可导入"
else
    bad "原生依赖导入失败"
    "$PKG/python/bin/python3" -c "import fitz, uvicorn, fastapi" 2>&1 \
        | tail -5 | sed 's/^/      /'
fi

# ---------------------------------------------------------------- 架构
echo
echo "6) 架构一致性"
arch_pkg=$(file -b "$PKG/python/bin/python3" 2>/dev/null | head -1)
echo "  $arch_pkg"
host=$(uname -m)
case "$host" in
    arm64)
        case "$arch_pkg" in
            *arm64*) ok "与 arm64 机器匹配" ;;
            *) bad "包内二进制与 arm64 机器不匹配" ;;
        esac ;;
    x86_64)
        case "$arch_pkg" in
            *x86_64*) ok "与 x86_64 机器匹配" ;;
            *) bad "包内二进制与 x86_64 机器不匹配" ;;
        esac ;;
esac

echo
echo "==================== 结果 ===================="
echo "  通过 $PASS 项，失败 $FAIL 项"
if [ $FAIL -eq 0 ]; then
    echo "  ✅ 这个包在这台 Mac 上可以正常运行"
    exit 0
fi
echo "  ❌ 有未通过项，见上面 ❌ 标记"
exit 1
