"""極輕量 Spotify 啟動監聽背景服務。

不載入 Qt 介面框架，僅以低資源輪詢偵測本機 Spotify.exe 的啟動狀態：
- 當偵測到 Spotify 剛開啟時，自動啟動迷你播放器。
- 若在 Spotify 執行期間使用者手動關閉迷你播放器，不會重複打擾，
  直到下次關閉並重新開啟 Spotify 時才會再次自動彈出。
"""

from __future__ import annotations

import sys
import time

from binding_utils import (
    WATCHER_MUTEX_NAME,
    SingleInstanceMutex,
    is_player_running,
    is_spotify_running,
    launch_player,
)


def main() -> int:
    mutex = SingleInstanceMutex(WATCHER_MUTEX_NAME)
    if not mutex.acquire():
        # 已有另一份監聽服務在背景執行，直接安靜離開
        return 0

    try:
        # 服務剛啟動時，如果 Spotify 本來就開著，先同步叫出迷你播放器一次
        was_running = is_spotify_running()
        if was_running and not is_player_running():
            launch_player()

        while True:
            time.sleep(1.8)
            now_running = is_spotify_running()
            if now_running and not was_running:
                # 稍微等待 Spotify 完成初始化再彈出迷你播放器
                time.sleep(0.8)
                if is_spotify_running() and not is_player_running():
                    launch_player()
            was_running = now_running
    except KeyboardInterrupt:
        pass
    finally:
        mutex.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
