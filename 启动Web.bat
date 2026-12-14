@echo off
chcp 65001 >nul
title ACE Music Studio
cd /d "%~dp0"
echo ============================================
echo   ACE Music Studio - AI Music Creator
echo ============================================
echo.
echo Starting web server...
echo Then open: http://127.0.0.1:8210
echo.
echo ComfyUI engine will auto-start when you click
echo "Start Engine" on the page (first launch ~1-2 min).
echo.
python server.py
pause
