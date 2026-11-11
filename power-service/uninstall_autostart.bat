@echo off
setlocal
chcp 65001 >nul
echo === PowerService uninstall ===
schtasks /Delete /TN "PowerService" /F >nul 2>&1
netsh advfirewall firewall delete rule name="PowerService 8766" >nul 2>&1
call "%~dp0stop.bat"
echo Autostart removed.
