@echo off
rem Fabrique un apercu de la video envoyee quand un call atteint un gros palier (reglage
rem [alerts] video de config.toml), a partir du call le mieux monte de la memoire du bot,
rem et l'ouvre. Rien n'est envoye sur Telegram.
cd /d "%~dp0"
call start.bat --video
