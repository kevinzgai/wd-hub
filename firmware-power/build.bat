@echo off
setlocal
chcp 65001 >nul
rem Build power-board. Edit sdkconfig (NOT sdkconfig.defaults - the generated one wins)
rem to set CONFIG_POWER_WIFI_SSID / CONFIG_POWER_WIFI_PASS before running this.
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
echo [1/2] Reconfigure ^(reads sdkconfig^) ...
"%TOOLS%\cmake\4.0.3\bin\cmake.exe" -G Ninja -B build -DPYTHON_DEPS_CHECKED=1 -DPYTHON="%PY%" -DESP_PLATFORM=1 -DIDF_TARGET=esp32s3 -DCCACHE_ENABLE=False .
if errorlevel 1 goto :fail
echo [2/2] Build ...
"%TOOLS%\ninja\1.12.1\ninja.exe" -C build -j8
if errorlevel 1 goto :fail
echo.
echo OK: build\power-board.bin
goto :eof
:fail
echo [ERROR] build failed
exit /b 1
