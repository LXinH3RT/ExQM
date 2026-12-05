@echo off
chcp 65001 >nul
cd /d "%~dp0"


set "PYW=%~dp0python\pythonw.exe"
set "PY=%~dp0python\python.exe"
set "HERE=%~dp0"
set "LOG=%~dp0data\service.log"

if not exist "%~dp0launcher.py" (
    set "MSG=找不到 launcher.py，安装目录可能不完整。"
    set "HINT=请把整个压缩包重新解压一次，不要只把个别文件拖出来。"
    goto :fail
)

if not exist "%PY%" (
    set "MSG=找不到内置的 Python 运行环境：%PY%"
    set "HINT=安装目录可能不完整，请重新解压整个压缩包。"
    goto :fail
)

"%PY%" -c "import sys" >nul 2>&1
if errorlevel 1 (
    set "MSG=内置的 Python 无法运行。"
    set "HINT=常见原因：下载或解压不完整、被杀毒软件拦截、解压到了只读位置。"
    goto :fail
)

set "PROBE=unknown"
if not exist "%~dp0data" mkdir "%~dp0data" >nul 2>&1
set "PROBEFILE=%~dp0data\.probe.txt"
"%PY%" -c "import sys;print(sys.version.split()[0])" >"%PROBEFILE%" 2>nul
if not errorlevel 1 (
    set /p PROBE=<"%PROBEFILE%"
)
if exist "%PROBEFILE%" del "%PROBEFILE%" >nul 2>&1

if not exist "%~dp0apps\web\dist\index.html" (
    set "MSG=前端文件缺失，页面会打不开。"
    set "HINT=安装目录可能不完整，请重新解压整个压缩包。"
    goto :fail
)

if "%EXQM_DRY_RUN%"=="1" (
    echo 检查通过：Python %PROBE%，目录 %HERE%
    exit /b 0
)

start "" "%PYW%" "%~dp0launcher.py"
exit /b 0

:fail
if not exist "%~dp0data" mkdir "%~dp0data" >nul 2>&1
echo.
echo   %MSG%
echo.
echo   %HINT%
echo.
echo   诊断信息（反馈问题时请附上这一段）：
echo     目录    %HERE%
echo     系统    %OS%
echo     启动器  %PY%
echo     前端    %HERE%apps\web\dist\index.html
echo     版本    %PROBE%
if defined LOG (
    >>"%LOG%" echo [%date% %time%] 启动失败：%MSG%
    >>"%LOG%" echo    目录 %HERE%
    >>"%LOG%" echo    启动器 %PY%
    >>"%LOG%" echo    版本 %PROBE%
)
echo   ---------- 以上信息同时写入 data\service.log ----------
echo.
pause
exit /b 1
