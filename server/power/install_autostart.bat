@echo off
setlocal
chcp 65001 >nul
set "PY=C:\Users\Administrator\AppData\Local\Programs\Python\Python314\pythonw.exe"
set "DIR=%~dp0"
set "SCRIPT=%DIR%power_service.py"
set "TASK=PowerService"

echo === PowerService install ===

REM PowerService runs on 8766. The original power_monitor.py Web board keeps 8765
REM untouched -- they are independent, no need to stop either one.

REM --- Allow LAN inbound on TCP 8766 (needs Administrator) ---
netsh advfirewall firewall delete rule name="PowerService 8766" >nul 2>&1
netsh advfirewall firewall add rule name="PowerService 8766" dir=in action=allow protocol=TCP localport=8766 >nul 2>&1
if errorlevel 1 echo [WARN] Firewall rule not added. Re-run this file as Administrator if the board cannot connect.

REM --- Register logon task. Paths contain no spaces, so no nested quoting needed. ---
schtasks /Create /TN "%TASK%" /TR "%PY% %SCRIPT% --host 0.0.0.0 --port 8766" /SC ONLOGON /RL HIGHEST /F
if errorlevel 1 goto :fail

schtasks /Run /TN "%TASK%" >nul 2>&1
echo.
echo Installed. Service URL: http://192.168.0.89:8766/api/power
echo Log file: %DIR%power-service.log
echo Verify:   curl http://127.0.0.1:8766/api/power
goto :eof

:fail
echo [ERROR] schtasks failed. Try running as Administrator.
exit /b 1
