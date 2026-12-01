@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem ---------------------------------------------------------------
rem 启动 ExQM：后台起服务 + 打开浏览器 GUI。
rem
rem launcher.py 用 pythonw.exe 跑（无控制台窗口，双击不闪黑框）。
rem
rem 这里**同步等待** launcher 结束并检查退出码：pythonw 没有控制台，
rem 任何异常都会被吞掉，用户只会看到「双击了但什么也没发生」。
rem 等待最多 40 秒（launcher 内部等健康检查最长 15 秒 + 启动浏览器观察 2 秒），
rem 正常情况几秒就返回。
rem ---------------------------------------------------------------

set "PYW=%~dp0.venv\Scripts\pythonw.exe"
set "LOG=%~dp0data\service.log"

if not exist "%PYW%" (
    echo.
    echo   找不到 Python 运行环境：
    echo     %PYW%
    echo.
    echo   如果这是解压出来的免安装版，请改用包内的「启动.bat」。
    echo.
    pause
    exit /b 1
)

if not exist "%~dp0launcher.py" (
    echo.
    echo   找不到 launcher.py，安装目录可能不完整。
    echo.
    pause
    exit /b 1
)

rem 后台启动 launcher（它自己不占控制台，服务进程又比它活得更久）
start "" /b "%PYW%" "%~dp0launcher.py"

rem 等端口真的起来（最多 40 秒）
set "OK="
for /l %%i in (1,1,40) do (
    if not defined OK (
        powershell -NoProfile -Command "try{(Invoke-WebRequest 'http://127.0.0.1:8100/api/health' -UseBasicParsing -TimeoutSec 1)|Out-Null;exit 0}catch{exit 1}" >nul 2>&1
        if not errorlevel 1 set "OK=1"
        if not defined OK powershell -NoProfile -Command "Start-Sleep -Milliseconds 800" >nul 2>&1
    )
)

if defined OK (
    echo.
    echo   ExQM 已启动：http://127.0.0.1:8100
    echo   浏览器应当已经打开；没打开就手动访问上面的地址。
    echo   关闭本窗口不影响服务运行。
    echo.
    powershell -NoProfile -Command "Start-Sleep -Seconds 2" >nul 2>&1
    exit /b 0
)

echo.
echo   服务没能在 40 秒内就绪。最后几行日志：
echo   ------------------------------------------------------------
if exist "%LOG%" (
    powershell -NoProfile -Command "Get-Content -LiteralPath '%LOG%' -Tail 15 -ErrorAction SilentlyContinue" 2>nul
) else (
    echo   （没有日志文件）
)
echo   ------------------------------------------------------------
echo.
echo   常见原因：端口 8100 被别的程序占用。
echo   可设环境变量 TIKU_PORT 换一个端口后重试。
echo.
pause
exit /b 1
