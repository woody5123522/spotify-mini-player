@echo off
chcp 65001 >nul
cd /d "%~dp0"
".venv\Scripts\python.exe" -c "from binding_utils import enable_spotify_binding; p = enable_spotify_binding(); print('已啟用與 Spotify 綁定自動啟動：', p)"
pause
