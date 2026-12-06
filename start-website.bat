@echo off
setlocal
title MARS Website Server
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0scripts\start-website.ps1" %*
if errorlevel 1 (
    pause
    exit /b 1
)
