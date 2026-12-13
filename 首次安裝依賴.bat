@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在建立 Python 虛擬環境並安裝必要套件...
python -m venv .venv
if errorlevel 1 (
    echo 建立虛擬環境失敗，請確認已安裝 Python 3.10 以上版本並加入 PATH。
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\pip.exe" install -r requirements.txt
echo.
echo 安裝完成！現在可以雙擊「啟動_Spotify迷你播放器.vbs」使用，或執行「啟用_綁定Spotify自動啟動.bat」。
pause
