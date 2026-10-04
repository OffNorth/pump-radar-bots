@echo off
rem Affiche la liste actuelle des bons callers et la raison de leur selection.
rem Peut etre lance pendant que le bot tourne.
cd /d "%~dp0"
call start.bat --callers
