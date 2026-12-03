@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

rem 自动探测 Python：项目 .venv 优先，其次 FUPAN_PYTHON，再次 PATH，最后 conda
rem 注意：rem 行里不要出现重定向符，cmd 仍会把它当成重定向并生成垃圾文件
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
