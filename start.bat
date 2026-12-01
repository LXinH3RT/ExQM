@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem ---------------------------------------------------------------
rem 启动 ExQM：后台起服务 + 在浏览器里打开 GUI。
rem
rem 这个 bat 刻意做得极简：启动 launcher.py 后就退出，**不做任何轮询**。
rem
rem 早先的版本会在 bat 里循环探测端口、每轮调 powershell.exe，
rem 结果是屏幕上疯狂闪 cmd 窗口（每轮两个进程，40 轮 = 80 次弹窗）。
rem 那种「在 bat 里等」的做法本身就是错的：等待与判定都交给
rem launcher.py（Python 里做这件事没有任何窗口、也不会有额外的进程开销）。
rem
rem launcher.py 用 pythonw.exe 运行：无控制台窗口。它会自己
rem 等健康检查通过、拉起浏览器，并写日志到 data/service.log。
rem ---------------------------------------------------------------

set "PYW=%~dp0.venv\Scripts\pythonw.exe"

if not exist "%PYW%" (
    echo.
    echo   找不到 Python 运行环境：
    echo     %PYW%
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

rem 前端产物由后端直接挂载，缺了它页面会是一片空白。先说明白，
rem 别让用户对着白屏猜是不是软件坏了。
if not exist "%~dp0apps\web\dist\index.html" (
    echo.
    echo   前端还没构建，页面会打不开。请先在命令行执行：
    echo     cd /d "%~dp0apps\web"
    echo     pnpm install
    echo     pnpm build
    echo.
    pause
    exit /b 1
)

rem 启动后立刻返回。不加 /wait：launcher 只负责起服务与开浏览器，
rem 它自己几秒内就会退出，而服务进程比它活得更久。
start "" "%PYW%" "%~dp0launcher.py"
exit /b 0
