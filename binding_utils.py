"""Windows 單一實例鎖、Spotify 程序偵測與開機自動監聽管理工具。"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

import psutil

APP_DIR = Path(__file__).resolve().parent
PYTHONW_EXE = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
PLAYER_SCRIPT = APP_DIR / "mini_player.py"
WATCHER_SCRIPT = APP_DIR / "spotify_watcher.py"

STARTUP_DIR = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
STARTUP_VBS = STARTUP_DIR / "SpotifyMiniPlayer_Watcher.vbs"

PLAYER_MUTEX_NAME = "Global\\Antigravity_SpotifyMiniPlayer_Instance_v1"
WATCHER_MUTEX_NAME = "Global\\Antigravity_SpotifyMiniPlayer_Watcher_v1"

ERROR_ALREADY_EXISTS = 183


class SingleInstanceMutex:
    """使用 Windows Named Mutex 確保同一程式只執行單一實例。"""

    def __init__(self, name: str) -> None:
        self._name = name
        self._handle: Optional[int] = None
        self.already_running = False

    def acquire(self) -> bool:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateMutexW(None, False, self._name)
        last_err = ctypes.get_last_error()
        if not handle:
            return False
        self._handle = handle
        if last_err == ERROR_ALREADY_EXISTS:
            self.already_running = True
            return False
        self.already_running = False
        return True

    def release(self) -> None:
        if self._handle:
            ctypes.windll.kernel32.CloseHandle(self._handle)
            self._handle = None


def is_mutex_held(name: str) -> bool:
    """檢查指定 Named Mutex 是否正被其他程序持有（不影響原程序）。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    SYNCHRONIZE = 0x00100000
    handle = kernel32.OpenMutexW(SYNCHRONIZE, False, name)
    if handle:
        kernel32.CloseHandle(handle)
        return True
    return False


def is_spotify_running() -> bool:
    """檢查本機 Spotify 桌面客戶端（Spotify.exe）是否正在執行。"""
    for proc in psutil.process_iter(["name"]):
        try:
            name = proc.info.get("name")
            if name and name.lower() == "spotify.exe":
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return False


def is_player_running() -> bool:
    return is_mutex_held(PLAYER_MUTEX_NAME)


def is_watcher_running() -> bool:
    return is_mutex_held(WATCHER_MUTEX_NAME)


def launch_player() -> None:
    """以無黑框模式啟動迷你播放器（若尚未啟動）。"""
    if is_player_running():
        return
    exe = str(PYTHONW_EXE if PYTHONW_EXE.exists() else Path(sys.executable))
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(
        [exe, str(PLAYER_SCRIPT)],
        cwd=str(APP_DIR),
        creationflags=creation_flags,
        close_fds=True,
    )


def launch_watcher() -> None:
    """以無黑框模式啟動背景 Spotify 監聽服務（若尚未啟動）。"""
    if is_watcher_running():
        return
    exe = str(PYTHONW_EXE if PYTHONW_EXE.exists() else Path(sys.executable))
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(
        [exe, str(WATCHER_SCRIPT)],
        cwd=str(APP_DIR),
        creationflags=creation_flags,
        close_fds=True,
    )


def stop_watcher() -> None:
    """結束背景執行中的 spotify_watcher.py。"""
    target = str(WATCHER_SCRIPT).lower()
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            cmdline = proc.info.get("cmdline") or []
            if any(target in str(arg).lower() or "spotify_watcher.py" in str(arg).lower() for arg in cmdline):
                proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue


def is_autostart_enabled() -> bool:
    return STARTUP_VBS.exists()


def enable_spotify_binding() -> Path:
    """寫入 Windows 個人開機啟動腳本，並立即啟動背景監聽服務。"""
    STARTUP_DIR.mkdir(parents=True, exist_ok=True)
    vbs_content = (
        'Set WshShell = CreateObject("WScript.Shell")\n'
        f'WshShell.Run """{PYTHONW_EXE}"" ""{WATCHER_SCRIPT}""", 0, False\n'
    )
    STARTUP_VBS.write_text(vbs_content, encoding="utf-8")
    launch_watcher()
    return STARTUP_VBS


def disable_spotify_binding() -> None:
    """移除 Windows 開機啟動腳本並停止背景監聽服務。"""
    try:
        if STARTUP_VBS.exists():
            STARTUP_VBS.unlink()
    except OSError:
        pass
    stop_watcher()
