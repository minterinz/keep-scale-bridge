@echo off
setlocal
if exist "%~dp0config.cmd" call "%~dp0config.cmd"
if "%SCALE_MAC%"=="" (
    echo [!] SCALE_MAC is not set. Copy config.example.cmd to config.cmd first.
    pause
    exit /b 1
)
echo scale-bridge on http://127.0.0.1:8787
where python >nul 2>&1 && (python "%~dp0server.py") || (py "%~dp0server.py")
pause
