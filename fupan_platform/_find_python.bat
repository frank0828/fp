@echo off
rem ============================================================
rem  公共脚本：探测可用的 Python 解释器，并把结果写入调用者的 PY 变量
rem  用法： call "%~dp0_find_python.bat"   然后判断 if not defined PY
rem  注意：本文件不能使用 setlocal，否则变量无法传回调用者
rem
rem  优先级：FUPAN_PYTHON > 项目 .venv > PATH 中的 python > 常见 conda 路径
rem  不再强制依赖 conda，没有装 conda 的机器也能直接运行。
rem ============================================================

set "PY="
if defined FUPAN_PYTHON if exist "%FUPAN_PYTHON%" set "PY=%FUPAN_PYTHON%"

rem 项目根目录下的虚拟环境（d:\work\fp\.venv），优先于系统 Python
if not defined PY (
    for %%V in ("%~dp0..\.venv" "%~dp0.venv") do (
        if not defined PY if exist "%%~V\Scripts\python.exe" (
            for %%P in ("%%~V\Scripts\python.exe") do set "PY=%%~fP"
        )
    )
)

rem PATH 中的 python（跳过 Microsoft Store 的 WindowsApps 占位程序）
if not defined PY (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        if not defined PY (
            echo %%P | find /i "WindowsApps" >nul || set "PY=%%P"
        )
    )
)

rem 最后尝试常见 conda 安装位置
if not defined PY (
    for %%P in (
        "%USERPROFILE%\anaconda3\python.exe"
        "%USERPROFILE%\miniconda3\python.exe"
        "C:\ProgramData\anaconda3\python.exe"
        "C:\ProgramData\miniconda3\python.exe"
    ) do (
        if not defined PY if exist %%P set "PY=%%~P"
    )
)

exit /b 0
