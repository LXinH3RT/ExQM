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
rem launcher.py（Python 里做这件事没有任何窗口、也没有额外进程开销）。
rem
rem launcher.py 用 pythonw.exe 运行：无控制台窗口。它会自己
rem 等健康检查通过、拉起浏览器，并写日志到 data/service.log。
rem ---------------------------------------------------------------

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

rem 真跑一次，别只看文件在不在。文件齐全却跑不起来的情况确实存在：
rem 解压被杀毒软件截断、下载不完整、解压到只读介质上。
rem 用退出码判断，不解析输出——输出里可能有各种特殊字符。
"%PY%" -c "import sys" >nul 2>&1
if errorlevel 1 (
    set "MSG=内置的 Python 无法运行。"
    set "HINT=常见原因：下载或解压不完整、被杀毒软件拦截、解压到了只读位置。"
    goto :fail
)

rem 取版本号仅用于诊断信息，失败就留 unknown。
rem 这里不能用 for /f 套引号调外部程序：cmd 会把整串当命令重新解析，
rem 结果抓回来的是「不是内部或外部命令」这类报错文本。用临时文件最稳，
rem 且必须写在包内 data\ 下——%TEMP% 在某些受限账户下不可写。
set "PROBE=unknown"
if not exist "%~dp0data" mkdir "%~dp0data" >nul 2>&1
set "PROBEFILE=%~dp0data\.probe.txt"
"%PY%" -c "import sys;print(sys.version.split()[0])" >"%PROBEFILE%" 2>nul
if not errorlevel 1 (
    set /p PROBE=<"%PROBEFILE%"
)
if exist "%PROBEFILE%" del "%PROBEFILE%" >nul 2>&1

rem 前端产物由后端直接挂载，缺了它页面会是一片空白。先说明白，
rem 别让用户对着白屏猜是不是软件坏了。
if not exist "%~dp0apps\web\dist\index.html" (
    set "MSG=前端文件缺失，页面会打不开。"
    set "HINT=安装目录可能不完整，请重新解压整个压缩包。"
    goto :fail
)

rem 供自动构建做回归测试：只跑检查、不真正启动。
rem 没有这个开关，CI 就只能绕过这个脚本直接起 uvicorn，
rem 于是脚本自身的错误永远测不出来。
if "%EXQM_DRY_RUN%"=="1" (
    echo 检查通过：Python %PROBE%，目录 %HERE%
    exit /b 0
)

rem 启动后立刻返回。不加 /wait：launcher 只负责起服务与开浏览器，
rem 它自己几秒内就会退出，而服务进程比它活得更久。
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
