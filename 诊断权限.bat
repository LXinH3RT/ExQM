@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo.
echo   诊断：把本机的权限状态与浏览器启动结果写进 data\token.log
echo   窗口会停留几秒，请看完再关。
echo.
".venv\Scripts\python.exe" "scripts\probe_token.py"
echo.
echo   ---- 结果 ----
type "data\token.log"
echo.
echo   ------------------------------------------------------------
echo   请把上面「===== token probe =====」到「===== end =====」之间的
echo   内容发给开发者。
echo   ------------------------------------------------------------
pause
