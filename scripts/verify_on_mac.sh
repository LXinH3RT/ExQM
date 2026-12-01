#!/bin/bash
# 在一台真实的 Mac 上验证发布包能否双击即用。
#
# 为什么需要这个脚本：v1.0.1 的 macOS 包在真机上双击直接失败，而 CI 的
# 冒烟测试是**自己起 uvicorn** 的，完全绕过了 start.command，所以那个
# bug 一路走到了用户手上。这道验证必须走用户的真实入口。
#
# 用法（在 Mac 上）：
#     chmod +x scripts/verify_on_mac.sh
#     ./scripts/verify_on_mac.sh ~/Downloads/ExQM-1.0.1-macos-arm64.zip
#
# 退出码 0 表示通过。

set -u

ZIP="${1:-}"
if [ -z "$ZIP" ] || [ ! -f "$ZIP" ]; then
    echo "用法：$0 <发布包.zip>"
    exit 2
fi

PASS=0
FAIL=0
ok()   { echo "  ✅ $1"; PASS=$((PASS+1)); }
bad()  { echo "  ❌ $1"; FAIL=$((FAIL+1)); }

echo "机器：$(uname -m)  macOS $(sw_vers -productVersion 2>/dev/null)"

WORK=$(mktemp -d "${TMPDIR:-/tmp}/exqm-macverify-XXXXXX")
trap 'rm -rf "$WORK"' EXIT

echo
echo "1) 用系统的解压工具解压（与用户双击的行为一致）"
ditto -x -k "$ZIP" "$WORK" 2>/dev/null || unzip -q "$ZIP" -d "$WORK"
PKG=$(find "$WORK" -maxdepth 1 -mindepth 1 -type d | head -1)
[ -n "$PKG" ] || { echo "  解压失败"; exit 1; }
echo "  包目录：$(basename "$PKG")"

echo
echo "2) 解压后的权限位"
for f in python/bin/python3 start.command; do
    if [ -x "$PKG/$f" ]; then
        ok "$f 可执行"
    else
        # 这一项是 v1.0.1 的失败点：文件在、但不可执行
        bad "$f 不可执行（ls: $(ls -l "$PKG/$f" 2>/dev/null | awk '{print $1}')）"
    fi
done

echo
echo "3) 抹掉可执行位后启动脚本能否自愈（最坏解压器）"
chmod 644 "$PKG/python/bin/python3" "$PKG/start.command" 2>/dev/null
out=$(cd "$PKG" && EXQM_DRY_RUN=1 ./start.command 2>&1)
rc=$?
if [ $rc -eq 0 ] && echo "$out" | grep -q "检查通过"; then
    ok "自愈成功：$(echo "$out" | grep 检查通过)"
else
    bad "自愈失败（rc=$rc）"
    echo "$out" | sed 's/^/      /'
fi
if [ -x "$PKG/start.command" ]; then
    ok "start.command 已补回可执行位"
else
    bad "start.command 仍不可执行"
fi

echo
echo "4) 真的启动服务并确认页面资源被请求"
# 用一个游离端口，不干扰用户可能已在运行的实例
PORT=8199
rm -f "$PKG/data/tiku.db" "$PKG/data/tiku.db-wal" "$PKG/data/tiku.db-shm"
TIKU_NO_UPDATE_CHECK=1 TIKU_PORT=$PORT \
    "$PKG/python/bin/python3" launcher.py >/dev/null 2>&1 &
LPID=$!
sleep 1

ready=0
for i in $(seq 1 60); do
    if curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
        ready=1; break
    fi
    sleep 0.5
done
if [ $ready -eq 1 ]; then ok "健康检查通过（${i}00ms 内）"; else bad "服务没起来"; fi

if [ $ready -eq 1 ]; then
    home=$(curl -fsS "http://127.0.0.1:$PORT/")
    # **只看首页是 200 会误把空壳当成功**——必须看到 /assets/ 引用
    if echo "$home" | grep -q '/assets/'; then
        ok "首页引用了 /assets/"
    else
        bad "首页里没有 /assets/ 引用（前端可能没挂上）"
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

kill $LPID 2>/dev/null || true
pkill -f "TIKU_PORT=$PORT" 2>/dev/null || true
# 关掉这次验证拉起的服务（按端口找，避免误杀用户自己的实例）
lsof -ti tcp:$PORT 2>/dev/null | xargs kill 2>/dev/null || true

echo
echo "5) 原生依赖"
if "$PKG/python/bin/python3" -c "import fitz, uvicorn, fastapi; print('ok')" 2>/dev/null | grep -q ok; then
    ok "fitz / uvicorn / fastapi 均可导入"
else
    bad "原生依赖导入失败"
    "$PKG/python/bin/python3" -c "import fitz, uvicorn, fastapi" 2>&1 | tail -5 | sed 's/^/      /'
fi

echo
echo "6) 架构一致性"
arch_pkg=$(file -b "$PKG/python/bin/python3" | head -1)
echo "  $arch_pkg"
case "$(uname -m)" in
    arm64) echo "$arch_pkg" | grep -q arm64 && ok "与 arm64 机器匹配" \
              || bad "包内是 $(echo $arch_pkg | cut -d' ' -f1)，与 arm64 机器不匹配" ;;
    x86_64) echo "$arch_pkg" | grep -q x86_64 && ok "与 x86_64 机器匹配" \
              || bad "包内是 $(echo $arch_pkg | cut -d' ' -f1)，与 x86_64 机器不匹配" ;;
esac

echo
echo "==================== 结果 ===================="
echo "  通过 $PASS 项，失败 $FAIL 项"
[ $FAIL -eq 0 ] && echo "  ✅ 这个包在这台 Mac 上可以双击即用" \
                || echo "  ❌ 有未通过项，见上面 ❌ 标记"
exit $([ $FAIL -eq 0 ] && echo 0 || echo 1)
