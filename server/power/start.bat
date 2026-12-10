@echo off
setlocal
chcp 65001 >nul
set "PY=C:\Users\Administrator\AppData\Local\Programs\Python\Python314\pythonw.exe"
set "DIR=%~dp0"
start "" "%PY%" "%DIR%power_service.py" --host 0.0.0.0 --port 8766
echo PowerService starting on 0.0.0.0:8766
echo Check: curl http://127.0.0.1:8766/api/power
echo Log:   %DIR%power-service.log
ping -n 4 127.0.0.1 >nul
curl -s --max-time 3 http://127.0.0.1:8766/health
echo.
