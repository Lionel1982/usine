@echo off
rem Lance la nouvelle Usine (tableau de bord + orchestrateur) et la relance 60 s apres un arret sur erreur.
rem Une seule Usine par machine : si une autre tourne deja, ce lancement s'arrete (code 3) au lieu de boucler.
rem Arret volontaire : fermer cette fenetre (les processus lances par l'Usine s'arretent avec elle).
title USINE - ne pas fermer (relance auto)
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
if "%USINE_HOME%"=="" set USINE_HOME=%CD%\.home
:boucle
echo [%date% %time%] demarrage >> "%USINE_HOME%\usine.log"
".venv\Scripts\usine.exe" serve >> "%USINE_HOME%\usine.log" 2>&1
set CODE=%errorlevel%
if "%CODE%"=="3" (
  echo [%date% %time%] une autre Usine tourne deja : ce lancement s'arrete >> "%USINE_HOME%\usine.log"
  exit /b 3
)
echo [%date% %time%] arret code %CODE%, relance dans 60 s >> "%USINE_HOME%\usine.log"
timeout /t 60 /nobreak > nul
goto boucle
