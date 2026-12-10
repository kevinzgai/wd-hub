@echo off
setlocal
chcp 65001 >nul
rem Flash the WorkBuddy board firmware (wb-board.bin) to the ESP32-S3.
rem   flash.bat          -> COM5 (USB-Serial/JTAG, VID_303A PID_1001)
rem   flash.bat COM6     -> another port
rem WARNING: this overwrites whatever firmware is currently on the board,
rem          including power-board.bin from firmware-power/.
set "PORT=%~1"
if "%PORT%"=="" set "PORT=COM5"
set "PROJ=%~dp0"
set "TOOLS=C:\Users\Administrator\.espressif\tools"
set "IDF_PATH=C:\esp\v6.1\esp-idf"
set "IDF_TOOLS_PATH=C:\Users\Administrator\.espressif"
set "ESP_IDF_VERSION=6.1.0"
set "LOCALAPPDATA=C:\Users\Administrator\AppData\Local"
set "ESP_ROM_ELF_DIR=%TOOLS%\esp-rom-elfs\20260528\"
set "PY=%IDF_TOOLS_PATH%\python_env\idf6.1_py3.13_env\Scripts\python.exe"
set "PATH=%TOOLS%\xtensa-esp-elf\esp-15.2.0_20251204\xtensa-esp-elf\bin;%TOOLS%\ninja\1.12.1;%TOOLS%\cmake\4.0.3\bin;%TOOLS%\idf-exe\1.0.3;%TOOLS%\ccache\4.12.1;%IDF_TOOLS_PATH%\python_env\idf6.1_py3.13_env\Scripts;%PATH%"

cd /d "%PROJ%" || exit /b 1
rem Offsets from partitions.csv: bootloader 0x0, partition table 0x8000,
rem otadata 0xf000, app ota_0 0x20000. Writing otadata resets the boot
rem selection to ota_0, so a stale OTA slot can't hijack the boot.
echo Flashing wb-board to %PORT% ...
"%PY%" -m esptool --chip esp32s3 -p %PORT% -b 460800 --before default_reset --after hard_reset write_flash --flash-mode dio --flash-freq 80m --flash-size 16MB 0x0 build/bootloader/bootloader.bin 0x8000 build/partition_table/partition-table.bin 0xf000 build/ota_data_initial.bin 0x20000 build/wb-board.bin
if errorlevel 1 goto :fail
echo Done.
goto :eof
:fail
echo [ERROR] flash failed. Check the cable, port and whether another serial monitor holds it.
exit /b 1
