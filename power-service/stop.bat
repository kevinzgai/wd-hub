@echo off
setlocal
chcp 65001 >nul
echo === PowerService stop ===
schtasks /End /TN "PowerService" >nul 2>&1
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8766" ^| findstr "LISTENING"') do (
    echo Stopping PID %%a
    taskkill /PID %%a /F >nul 2>&1
)
echo Done.
