@echo off
rem 15/12 : lancee seule, la boucle de code prenait le verrou et l usine complete ne demarrait plus (tache planifiee « Usine locale »).
rem Desormais ce fichier demarre l usine complete (tous les projets, tableau de bord, demandes) avec le lanceur de la racine.
call "%~dp0..\usine.cmd" start
