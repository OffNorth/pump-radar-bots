@echo off
rem Verifie le reglage (bot, groupe, droits, wallet) sans rien changer.
cd /d "%~dp0"
call start.bat --check
