@echo off
setlocal
echo ================================================
echo  keep-scale-bridge  autostart installer
echo ================================================
echo.
echo [1/3] Task Scheduler (current user, at logon) ...
schtasks /create /f /tn ScaleBridge /sc onlogon /tr "wscript.exe %~dp0background.vbs" >nul 2>&1
if not errorlevel 1 goto ok_task
echo     failed.
goto try2
:ok_task
echo     OK - scheduled task ScaleBridge created.
goto done
:try2
echo.
echo [2/3] Startup folder shortcut ...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0mk_shortcut.ps1" >nul 2>&1
if not errorlevel 1 goto ok_lnk
echo     failed.
goto try3
:ok_lnk
echo     OK - shortcut placed in Startup folder.
goto done
:try3
echo.
echo [3/3] Registry Run key ...
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v ScaleBridge /t REG_SZ /d "wscript.exe %~dp0background.vbs" /f >nul 2>&1
if not errorlevel 1 goto ok_reg
echo     failed.
echo.
echo All three methods failed. Log on as this desktop user and run again.
goto end
:ok_reg
echo     OK - Run key written.
:done
echo.
echo Autostart installed. It starts hidden at next logon.
echo UI: http://127.0.0.1:8787
:end
echo.
pause
