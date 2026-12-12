@echo off
rem Copy this file to config.cmd and edit the values.
rem Every launcher calls config.cmd if it exists.

set "SCALE_MAC=AA:BB:CC:DD:EE:FF"
set "HEIGHT_CM=170"
set "AGE=30"
set "SEX=1"
set "AUTO_SYNC=1"
rem Optional: point to a Garmin token dir. Empty = do not write to Garmin.
rem set "GARMIN_TOKEN_DIR=%~dp0data\tokens"
