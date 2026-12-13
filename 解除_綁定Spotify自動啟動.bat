@echo off
chcp 65001 >nul
cd /d "%~dp0"
".venv\Scripts\python.exe" -c "from binding_utils import disable_spotify_binding; disable_spotify_binding(); print('已停用與 Spotify 綁定自動啟動，並結束背景監聽服務。')"
pause
