@echo off
rem USINE : le seul fichier a lancer. Une fenetre, une icone dans la barre des taches, un navigateur sur l'interface.
rem Menu de l'icone : "Voir" ouvre l'interface, "Quitter" arrete l'usine (et ne la relance pas).
rem Bouton "Redemarrer" du tableau de bord : elle repart tout de suite. Si l'usine plante, elle repart toute seule apres 60 s. Si une autre usine tourne deja, ce lancement s'arrete.
title USINE
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
if "%USINE_HOME%"=="" set USINE_HOME=%CD%\.home
:boucle
echo [%date% %time%] demarrage >> "%USINE_HOME%\usine.log"
".venv\Scripts\python.exe" -m usine.cli start >> "%USINE_HOME%\usine.log" 2>&1
set CODE=%errorlevel%
if "%CODE%"=="4" (
  echo [%date% %time%] arret demande depuis l'icone : pas de relance >> "%USINE_HOME%\usine.log"
  exit /b 0
)
if "%CODE%"=="42" (
  echo [%date% %time%] redemarrage demande depuis le tableau de bord >> "%USINE_HOME%\usine.log"
  goto boucle
)
if "%CODE%"=="3" (
  echo [%date% %time%] une autre Usine tourne deja : ce lancement s'arrete >> "%USINE_HOME%\usine.log"
  exit /b 3
)
echo [%date% %time%] arret code %CODE%, relance dans 60 s >> "%USINE_HOME%\usine.log"
timeout /t 60 /nobreak > nul
goto boucle
