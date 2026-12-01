@echo off
setlocal
pushd "%~dp0"

echo [1/2] Starting strategy API on 127.0.0.1:5100
start "fupan-pyapi" cmd /c "conda run -n stock python -m pyapi"
timeout /t 16 >nul

echo [2/2] Starting web portal on http://127.0.0.1:8800
node "fupan\server.js" 8800

echo.
echo Web portal stopped. Close the strategy API window manually if it is still running.
popd
pause
endlocal
