@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
pushd "%~dp0"

rem Keep rem lines in this file ASCII only: under the GBK code page cmd
rem mis-decodes UTF-8 comments, and any redirect sign left in a rem line
rem is still treated as a redirect.

echo ==================================================
echo   停止复盘平台本地服务
echo     门户   http://127.0.0.1:1239
echo     策略   http://127.0.0.1:5100
echo ==================================================
echo.

call :stopPort 5100 "策略 API" graceful
call :stopPort 1239 "Web 门户" force

echo.
echo [DONE] 本地服务已停止。
echo        重新启动请双击「启动复盘平台.bat」。
popd
timeout /t 4 >nul
endlocal
exit /b 0


:stopPort
rem %1 = port, %2 = label, %3 = graceful|force
set "PORT=%~1"
set "LABEL=%~2"
set "MODE=%~3"
set "TPID="
for /f "tokens=5" %%A in ('netstat -ano -p tcp ^| findstr /r /c:":%PORT% .*LISTENING"') do (
    if not defined TPID set "TPID=%%A"
)
if not defined TPID (
    echo [SKIP] %LABEL% 未运行（端口 %PORT% 无监听）
    exit /b 0
)
echo [INFO] %LABEL% 占用端口 %PORT%，pid=!TPID!

if /i "%MODE%"=="graceful" (
    echo        先请求优雅退出 POST /shutdown ...
    curl.exe -s -X POST --noproxy "*" --max-time 3 http://127.0.0.1:%PORT%/shutdown >nul 2>&1
    timeout /t 2 >nul
    set "TPID="
    for /f "tokens=5" %%A in ('netstat -ano -p tcp ^| findstr /r /c:":%PORT% .*LISTENING"') do (
        if not defined TPID set "TPID=%%A"
    )
    if not defined TPID (
        echo [OK]   %LABEL% 已优雅退出
        exit /b 0
    )
    echo        优雅退出未生效，改为强制结束 pid=!TPID!
)

taskkill /F /PID !TPID! >nul 2>&1
if errorlevel 1 (
    echo [WARN] 结束 pid !TPID! 失败，可能已被其它方式停止
) else (
    echo [OK]   %LABEL% 已停止 pid=!TPID!
)
exit /b 0
