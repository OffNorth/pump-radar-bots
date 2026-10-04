@echo off
rem Liste les channels ou le bot Telegram a vu passer un message, avec leur identifiant
rem (la valeur a mettre dans TELEGRAM_CHAT_ID pour un channel prive).
cd /d "%~dp0"
call start.bat --channels
