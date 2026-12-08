@echo off
chcp 65001 >nul
setlocal
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
pushd "%~dp0"

rem Keep rem lines in this file ASCII only: under the GBK code page cmd
rem mis-decodes UTF-8 comments, and any redirect sign left in a rem line
rem is still treated as a redirect (that produced "'PAN_PYTHON' is not
rem recognized" on a fresh machine). See _find_python.bat for details.

echo [0/3] Locating Python and Node
call "%~dp0_find_python.bat"
if not defined PY (
    echo [ERROR] 未找到 Python 解释器。
    echo         请安装 Python 3.10+ 并勾选 Add to PATH，
    echo         或在项目根目录创建 .venv 后重试。
    pause
    exit /b 1
)

set "NODE="
for /f "delims=" %%P in ('where node 2^>nul') do (
    if not defined NODE set "NODE=%%P"
)
if not defined NODE (
    echo [ERROR] 未找到 node.exe，请安装 Node.js 18+ 并加入 PATH 后重试。
    pause
    exit /b 1
)

echo Python: %PY%
echo Node  : %NODE%
echo.

echo [1/3] Syncing read-only market data from MariaDB
"%PY%" sync_mysql_data.py --ensure
set "SYNC_RC=%errorlevel%"
if not "%SYNC_RC%"=="0" (
    echo.
    if "%SYNC_RC%"=="3" (
        echo [WARN] 每日更新（daily_update.py）正在运行，占用了同步锁。
        echo        等它跑完再启动平台；确认它已无需继续时，再结束那个 python 进程。
    ) else (
        if "%SYNC_RC%"=="4" (
            echo [ERROR] 当前 FUPAN_DATA_SOURCE 不是 mysql，本地没有可用行情缓存。
            echo         请检查 .env 里的数据库配置。
        ) else (
            echo [ERROR] MariaDB 同步失败，退出码 %SYNC_RC%。
            echo         请检查 .env 的数据库配置、网络连通性以及数据库服务是否已启动。
        )
    )
    pause
    exit /b 1
)

rem Reuse an already running instance instead of failing with EADDRINUSE.
netstat -ano | findstr /c:":1239 " | findstr /i "LISTENING" >nul
if not errorlevel 1 (
    echo [INFO] 门户已在运行：http://127.0.0.1:1239
    echo        无需重复启动。要重启请先关掉已有窗口，或结束占用 1239 的进程：
    echo          netstat -ano ^| findstr :1239
    start "" http://127.0.0.1:1239
    popd
    pause
    exit /b 0
)

echo [2/3] Starting strategy API on 127.0.0.1:5100
rem Prefer pythonw: it is a GUI-subsystem binary, so no console window is created at all.
rem A visible console here gets closed by accident, and the portal's ensurePy() watchdog
rem then silently restarts pyapi, which makes the window look impossible to close.
rem fupan\_pyapi.off exists when autostart was turned off in the portal UI.
set "PYW="
if /i "%PY:~-10%"=="python.exe" set "PYW=%PY:~0,-10%pythonw.exe"
if /i not exist "%PYW%" set "PYW="
netstat -ano | findstr /c:":5100 " | findstr /i "LISTENING" >nul
if not errorlevel 1 (
    echo [INFO] 策略 API 已在运行，沿用它。
) else (
    if exist "fupan\_pyapi.off" (
        echo [INFO] 已在门户里关闭「自动拉起」，本次不启动策略 API。
        echo        需要时打开门户的「运维 - 服务控制」手动启动。
    ) else (
        if defined PYW (
            start "" /b "%PYW%" -m pyapi --port 5100
            echo [INFO] 策略 API 已在后台启动（无窗口）
        ) else (
            start "fupan-pyapi" /min cmd /k ""%PY%" -m pyapi --port 5100"
        )
    )
)
timeout /t 12 >nul

echo [3/3] Starting web portal on http://127.0.0.1:1239
node "fupan\server.js" 1239

echo.
echo Web portal stopped. pyapi keeps running in background (no window);
echo to stop it: netstat -ano ^| findstr :5100  then  taskkill /F /PID xxx
popd
pause
endlocal
