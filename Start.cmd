@echo off
rem Bam dup file nay de mo Agent Tao Video (giao dien chi chay tren 127.0.0.1).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
if errorlevel 1 pause
