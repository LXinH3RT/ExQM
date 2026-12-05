@echo off
chcp 65001 >nul
cd /d "%~dp0"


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

start "" "%PYW%" "%~dp0launcher.py"
exit /b 0
