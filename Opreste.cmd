@echo off
rem Opreste serverul local MiniVerificari (de ex. inainte de actualizare).
"%~dp0app\runtime\python32\pythonw.exe" "%~dp0app\launcher.py" --stop
