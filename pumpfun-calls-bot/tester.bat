@echo off
rem Envoie un call de test dans le channel pour verifier le reglage (ou l'affiche si
rem Telegram n'est pas encore configure). Ne change rien a la memoire du bot.
cd /d "%~dp0"
call start.bat --test
