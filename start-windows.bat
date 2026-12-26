@echo off
cd /d "%~dp0"
where py >nul 2>nul && (py news.py --open --watch) || (python news.py --open --watch)
pause
