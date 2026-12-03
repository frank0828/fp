@echo off
rem ============================================================
rem  Shared helper: locate a usable Python interpreter and set PY.
rem  Usage: call "%~dp0_find_python.bat"   then test "if not defined PY"
rem  Do NOT use setlocal here, otherwise PY will not reach the caller.
rem
rem  Order: FUPAN_PYTHON, project .venv, python on PATH, common conda paths.
rem
rem  Keep this file ASCII-only on purpose. Under the GBK code page cmd
rem  mis-decodes UTF-8 Chinese comments, and a redirect sign left inside
rem  a rem line is still parsed as a redirect, which yields bogus commands
rem  such as "'PAN_PYTHON' is not recognized".
rem ============================================================

set "PY="

rem 1) explicit override
if defined FUPAN_PYTHON call :accept "%FUPAN_PYTHON%"

rem 2) project virtualenv: repo root .venv first, then fupan_platform/.venv
if not defined PY (
    for %%V in ("%~dp0..\.venv" "%~dp0.venv") do (
        if not defined PY call :accept "%%~V\Scripts\python.exe"
    )
)

rem 3) python on PATH, skipping the Microsoft Store stub
if not defined PY (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        if not defined PY (
            echo %%P | find /i "WindowsApps" >nul || set "PY=%%P"
        )
    )
)

rem 4) common conda install locations
if not defined PY (
    for %%P in (
        "%USERPROFILE%\anaconda3\python.exe"
        "%USERPROFILE%\miniconda3\python.exe"
        "C:\ProgramData\anaconda3\python.exe"
        "C:\ProgramData\miniconda3\python.exe"
    ) do (
        if not defined PY call :accept "%%~P"
    )
)

exit /b 0

:accept
rem Expand to a fully qualified path so callers never see the ".." segments.
if exist "%~1" for %%F in ("%~1") do set "PY=%%~fF"
exit /b 0
