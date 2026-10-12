@echo off
rem Ecoute le canal direct de pump.fun pendant 2 minutes et dit s'il est rapide en ce moment.
rem Rien n'est envoye. Peut etre lance pendant que le bot tourne.
cd /d "%~dp0"
call start.bat --live
