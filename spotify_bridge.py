"""本機 Spotify 客戶端橋接模組。

透過 Windows 系統媒體傳輸控制（SMTC）讀取本機 Spotify 客戶端目前的播放資訊與專輯封面，
並透過 Windows Core Audio（pycaw）即時讀取與調整 Spotify 獨立音量。
"""

from __future__ import annotations

import asyncio
import sys
import threading
from dataclasses import dataclass
from typing import Optional

# 讓 comtypes 預設以 MTA（COINIT_MULTITHREADED = 0）初始化，
# 避免與 WinRT SMTC 非同步回呼發生 STA 死鎖。
if not hasattr(sys, "coinit_flags"):
    sys.coinit_flags = 0

from PySide6.QtCore import QObject, Signal


@dataclass
class TrackState:
    connected: bool = False
    source_name: str = ""
    title: str = ""
    artist: str = ""
    album: str = ""
    is_playing: bool = False
    thumbnail_bytes: Optional[bytes] = None
    track_key: str = ""
    volume: float = 0.75
    muted: bool = False
    volume_target: str = "spotify"  # "spotify" | "system" | "none"


class SpotifyBridge(QObject):
    """在背景執行緒中與 Windows SMTC 和 Core Audio 溝通，並透過 Qt Signal 更新介面。"""

    state_changed = Signal(object)  # TrackState

    def __init__(self, spotify_only: bool = True, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._spotify_only = spotify_only
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        self._last_track_key: str = ""
        self._cached_thumb: Optional[bytes] = None
        self._last_emitted_sig: Optional[tuple] = None
        self._pending_volume_lock = threading.Lock()
        self._last_user_volume_ts: float = 0.0
        self._state = TrackState()

    @property
    def spotify_only(self) -> bool:
        return self._spotify_only

    def set_spotify_only(self, value: bool) -> None:
        self._spotify_only = value
        self._last_track_key = ""
        self._cached_thumb = None
        self._last_emitted_sig = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_thread, name="SpotifyBridgeThread", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    # --- UI 呼叫的控制方法 ---

    def toggle_play_pause(self) -> None:
        self._submit(self._cmd_toggle_play_pause())

    def next_track(self) -> None:
        self._submit(self._cmd_skip_next())

    def prev_track(self) -> None:
        self._submit(self._cmd_skip_prev())

    def set_volume(self, value: float) -> None:
        clamped = max(0.0, min(1.0, float(value)))
        self._submit(self._cmd_set_volume(clamped))

    def toggle_mute(self) -> None:
        self._submit(self._cmd_toggle_mute())

    def _submit(self, coro) -> None:
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(coro, self._loop)
        else:
            coro.close()

    # --- 背景執行緒主迴圈 ---

    def _run_thread(self) -> None:
        import comtypes

        # WinRT 非同步操作在無訊息迴圈的背景執行緒中必須使用 MTA，否則會死鎖；
        # pycaw（Windows Core Audio）同樣相容 MTA。
        com_initialized = False
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            com_initialized = True
        except OSError:
            pass
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._poll_loop())
        except RuntimeError:
            pass
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            loop.close()
            if com_initialized:
                comtypes.CoUninitialize()

    async def _poll_loop(self) -> None:
        while self._running:
            try:
                await self._poll_once()
            except Exception:
                pass
            await asyncio.sleep(0.35)

    # --- WinRT SMTC 查詢與控制 ---

    async def _get_target_session(self):
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as SessionManager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
        )

        manager = await SessionManager.request_async()
        sessions = manager.get_sessions()

        spotify_sessions = []
        for s in sessions:
            app_id = (s.source_app_user_model_id or "").lower()
            if "spotify" in app_id:
                spotify_sessions.append(s)

        if spotify_sessions:
            # 優先選正在播放的 Spotify session
            for s in spotify_sessions:
                try:
                    if s.get_playback_info().playback_status == PlaybackStatus.PLAYING:
                        return s
                except Exception:
                    pass
            return spotify_sessions[0]

        if self._spotify_only:
            return None

        return manager.get_current_session()

    async def _read_thumbnail(self, thumb_ref) -> Optional[bytes]:
        if thumb_ref is None:
            return None
        from winrt.windows.storage.streams import Buffer, InputStreamOptions

        stream = await thumb_ref.open_read_async()
        try:
            size = int(stream.size)
            if size <= 0:
                return None
            buf = Buffer(size)
            read_buf = await stream.read_async(buf, size, InputStreamOptions.READ_AHEAD)
            length = int(read_buf.length)
            if length <= 0:
                return None
            try:
                return bytes(read_buf)
            except TypeError:
                from winrt.windows.storage.streams import DataReader

                reader = DataReader.from_buffer(read_buf)
                arr = bytearray(length)
                reader.read_bytes(arr)
                return bytes(arr)
        finally:
            try:
                stream.close()
            except Exception:
                pass

    async def _poll_once(self) -> None:
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
        )

        session = await self._get_target_session()
        vol, muted, vol_target = self._read_audio_volume()

        if session is None:
            state = TrackState(
                connected=False,
                source_name="",
                title="",
                artist="",
                album="",
                is_playing=False,
                thumbnail_bytes=None,
                track_key="",
                volume=vol,
                muted=muted,
                volume_target=vol_target,
            )
            self._last_track_key = ""
            self._cached_thumb = None
            self._emit_if_changed(state)
            return

        app_id = session.source_app_user_model_id or ""
        info = await session.try_get_media_properties_async()
        playback = session.get_playback_info()

        title = (info.title or "").strip() if info else ""
        artist = (info.artist or "").strip() if info else ""
        album = (info.album_title or "").strip() if info else ""
        is_playing = bool(playback and playback.playback_status == PlaybackStatus.PLAYING)

        track_key = f"{app_id}|{title}|{artist}|{album}"
        if track_key != self._last_track_key or self._cached_thumb is None:
            thumb_bytes = None
            if info and info.thumbnail:
                try:
                    thumb_bytes = await self._read_thumbnail(info.thumbnail)
                except Exception:
                    thumb_bytes = None
            if track_key != self._last_track_key or thumb_bytes is not None:
                self._cached_thumb = thumb_bytes
            self._last_track_key = track_key

        source_name = "Spotify" if "spotify" in app_id.lower() else (app_id.split("!")[-1] or "媒體")
        state = TrackState(
            connected=True,
            source_name=source_name,
            title=title or "未命名曲目",
            artist=artist or album or source_name,
            album=album,
            is_playing=is_playing,
            thumbnail_bytes=self._cached_thumb,
            track_key=track_key,
            volume=vol,
            muted=muted,
            volume_target=vol_target,
        )
        self._emit_if_changed(state)

    def _emit_if_changed(self, state: TrackState) -> None:
        sig = (
            state.connected,
            state.source_name,
            state.title,
            state.artist,
            state.is_playing,
            state.track_key,
            len(state.thumbnail_bytes) if state.thumbnail_bytes else 0,
            round(state.volume, 3),
            state.muted,
            state.volume_target,
        )
        if sig != self._last_emitted_sig:
            self._last_emitted_sig = sig
            self._state = state
            self.state_changed.emit(state)

    async def _cmd_toggle_play_pause(self) -> None:
        session = await self._get_target_session()
        if not session:
            return
        try:
            ok = await session.try_toggle_play_pause_async()
            if not ok:
                if self._state.is_playing:
                    await session.try_pause_async()
                else:
                    await session.try_play_async()
        except Exception:
            pass
        await asyncio.sleep(0.08)
        await self._poll_once()

    async def _cmd_skip_next(self) -> None:
        session = await self._get_target_session()
        if not session:
            return
        try:
            await session.try_skip_next_async()
        except Exception:
            pass
        await asyncio.sleep(0.15)
        await self._poll_once()

    async def _cmd_skip_prev(self) -> None:
        session = await self._get_target_session()
        if not session:
            return
        try:
            await session.try_skip_previous_async()
        except Exception:
            pass
        await asyncio.sleep(0.15)
        await self._poll_once()

    # --- Windows Core Audio（pycaw）音量控制 ---

    def _get_spotify_audio_volumes(self):
        from pycaw.pycaw import AudioUtilities

        vols = []
        try:
            sessions = AudioUtilities.GetAllSessions()
            for s in sessions:
                proc = s.Process
                if proc is not None:
                    try:
                        name = (proc.name() or "").lower()
                    except Exception:
                        continue
                    if name == "spotify.exe":
                        vols.append(s.SimpleAudioVolume)
        except Exception:
            pass
        return vols

    def _get_system_endpoint_volume(self):
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        try:
            devices = AudioUtilities.GetSpeakers()
            if hasattr(devices, "EndpointVolume"):
                return devices.EndpointVolume
            interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            return cast(interface, POINTER(IAudioEndpointVolume))
        except Exception:
            return None

    def _read_audio_volume(self) -> tuple[float, bool, str]:
        spotify_vols = self._get_spotify_audio_volumes()
        if spotify_vols:
            try:
                v = float(spotify_vols[0].GetMasterVolume())
                m = bool(spotify_vols[0].GetMute())
                return max(0.0, min(1.0, v)), m, "spotify"
            except Exception:
                pass

        # 若 Spotify 尚未產生音訊工作階段（例如還沒開始播放），退回系統音量以確保滑桿可用
        endpoint = self._get_system_endpoint_volume()
        if endpoint is not None:
            try:
                v = float(endpoint.GetMasterVolumeLevelScalar())
                m = bool(endpoint.GetMute())
                return max(0.0, min(1.0, v)), m, "system"
            except Exception:
                pass

        return self._state.volume, self._state.muted, "none"

    async def _cmd_set_volume(self, value: float) -> None:
        spotify_vols = self._get_spotify_audio_volumes()
        if spotify_vols:
            for sv in spotify_vols:
                try:
                    sv.SetMasterVolume(value, None)
                    if value > 0.001 and sv.GetMute():
                        sv.SetMute(0, None)
                except Exception:
                    pass
        else:
            endpoint = self._get_system_endpoint_volume()
            if endpoint is not None:
                try:
                    endpoint.SetMasterVolumeLevelScalar(value, None)
                    if value > 0.001 and endpoint.GetMute():
                        endpoint.SetMute(0, None)
                except Exception:
                    pass
        await self._poll_once()

    async def _cmd_toggle_mute(self) -> None:
        spotify_vols = self._get_spotify_audio_volumes()
        if spotify_vols:
            try:
                target_mute = 0 if spotify_vols[0].GetMute() else 1
                for sv in spotify_vols:
                    sv.SetMute(target_mute, None)
            except Exception:
                pass
        else:
            endpoint = self._get_system_endpoint_volume()
            if endpoint is not None:
                try:
                    target_mute = 0 if endpoint.GetMute() else 1
                    endpoint.SetMute(target_mute, None)
                except Exception:
                    pass
        await self._poll_once()
