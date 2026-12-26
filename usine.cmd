@echo off
rem USINE : double-clic pour demarrer l usine et ouvrir le tableau de bord. Aussi : usine stop, usine restart, usine status
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0usine.ps1" %*
if errorlevel 1 (echo. & pause) else (timeout /t 5 > nul)
