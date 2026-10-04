@echo off
rem Fabrique un apercu de l'image envoyee quand un call atteint un gros palier, a partir du
rem call le mieux monte de la memoire du bot, et l'ouvre. Rien n'est envoye sur Telegram.
cd /d "%~dp0"
call start.bat --card
