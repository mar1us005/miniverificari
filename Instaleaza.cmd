@echo off
rem Creeaza scurtatura MiniVerificari pe desktop si porneste aplicatia.
"%~dp0app\runtime\python32\pythonw.exe" "%~dp0app\launcher.py" --shortcut
if errorlevel 1 goto :eof
start "" "%~dp0app\runtime\python32\pythonw.exe" "%~dp0app\launcher.py"
