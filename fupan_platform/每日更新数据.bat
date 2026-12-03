@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

rem Locate Python: project .venv first, then FUPAN_PYTHON, then PATH, then conda.
rem Keep rem lines ASCII-only: under the GBK code page a UTF-8 comment is
rem mis-decoded byte by byte and its remains run as a command ('x境变量').
call "%~dp0_find_python.bat"
if not defined PY (
    echo [ERROR] 未找到 Python 解释器。
    echo         请先在本目录执行： python -m venv ..\.venv
    echo         或设置环境变量 FUPAN_PYTHON 指向 python.exe 后重试。
    pause
    exit /b 1
)

echo Python: %PY%
"%PY%" daily_update.py %*
exit /b %errorlevel%
