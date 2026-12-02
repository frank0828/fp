@echo off
setlocal
pushd "%~dp0"

rem ===== 1. 选择 Python 解释器 =====
rem 探测逻辑抽到 _find_python.bat，两个启动脚本共用
rem 优先级：FUPAN_PYTHON > 项目 .venv > PATH 中的 python > 常见 conda 路径
call "%~dp0_find_python.bat"
if not defined PY (
    echo [ERROR] 未找到 Python 解释器。
    echo         请安装 Python 3.10+ 并勾选 Add to PATH，
    echo         或在项目根目录创建 .venv 后重试。
    pause
    exit /b 1
)

rem ===== 2. 选择 Node =====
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
if errorlevel 1 (
    echo MariaDB sync failed. Check .env and database connectivity.
    pause
    exit /b 1
)

echo [2/3] Starting strategy API on 127.0.0.1:5100
start "fupan-pyapi" cmd /k ""%PY%" -m pyapi --port 5100"
timeout /t 12 >nul

echo [3/3] Starting web portal on http://127.0.0.1:8800
node "fupan\server.js" 8800

echo.
echo Web portal stopped. Close the strategy API window manually if it is still running.
popd
pause
endlocal
