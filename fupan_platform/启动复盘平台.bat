@echo off
setlocal
pushd "%~dp0"

echo [1/3] Syncing read-only market data from MariaDB
conda run -n stock python sync_mysql_data.py --ensure
if errorlevel 1 (
    echo MariaDB sync failed. Check .env and database connectivity.
    pause
    exit /b 1
)

echo [2/3] Starting strategy API on 127.0.0.1:5100
start "fupan-pyapi" cmd /c "conda run -n stock python -m pyapi"
timeout /t 16 >nul

echo [3/3] Starting web portal on http://127.0.0.1:8800
node "fupan\server.js" 8800

echo.
echo Web portal stopped. Close the strategy API window manually if it is still running.
popd
pause
endlocal
