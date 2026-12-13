# Spotify Mini Player（手機通知欄風格桌面迷你播放器）

一款專為 Windows 設計的輕量無邊框圓角桌面懸浮播放器，外觀參考手機通知欄的媒體卡片風格，**直接接入本機正在使用的 Spotify 桌面客戶端**（免費版／Premium 皆適用，免登入、免申請 API、零延遲）。

## 功能特色

- **滿版專輯封面背景**：自動讀取本機 Spotify 目前播放曲目的專輯封面鋪滿卡片，搭配智慧主色漸層遮罩與換歌淡入淡出，確保文字與控制鍵清晰可讀。
- **極簡曲目顯示**：僅顯示目前播放的曲名與歌手（曲名過長時自動平滑跑馬燈捲動）。
- **直覺控制列**：中央為開始／暫停圓形主按鈕，左右為上一首／下一首。
- **底部橫向音量拉條**：
  - 透過 Windows Core Audio（`pycaw`）單獨調節本機 `Spotify.exe` 的混音音量，不影響系統其他軟體聲音。
  - 點擊左側喇叭圖示可一鍵靜音／取消靜音。
  - 游標停在卡片任意位置滾動**滑鼠滾輪**即可微調音量（±5%）。
- **自由拖動與記憶位置**：按住卡片任意空白處即可拖曳至螢幕任何位置，自動記住下次開啟座標。
- **跟隨 Spotify App 自動開關**：支援背景輕量監聽，開啟 Spotify 時自動彈出迷你播放器、關閉 Spotify 時自動收起退出，且不重複開啟多個視窗。
- **極簡外觀與右鍵選單**：滑鼠移入卡片右上角才顯示「永遠置頂」與「關閉」按鈕；右鍵選單可切換永遠置頂、背景柔焦微霧、僅鎖定 Spotify、開機綁定與收至系統匣。

## 系統需求

- Windows 10 / 11
- Python 3.10+（建議 3.11）
- Spotify Windows 桌面客戶端

## 快速安裝與使用

1. 下載或 clone 本專案：
   ```bash
   git clone https://github.com/woody5123522/spotify-mini-player.git
   cd spotify-mini-player
   ```
2. **首次安裝依賴**：雙擊執行 `首次安裝依賴.bat`（或手動建立虛擬環境並安裝 `requirements.txt`）：
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip.exe install -r requirements.txt
   ```
3. **啟動迷你播放器（無黑框）**：雙擊 `啟動_Spotify迷你播放器.vbs`
4. **綁定 Spotify 開關自動啟動（可選）**：
   - 在播放器上按右鍵勾選「跟隨 Spotify 自動啟動（開機生效）」，或雙擊 `啟用_綁定Spotify自動啟動.bat`。
   - 欲解除綁定可取消右鍵勾選，或雙擊 `解除_綁定Spotify自動啟動.bat`。

## 檔案結構

| 檔案 | 說明 |
| :--- | :--- |
| `mini_player.py` | PySide6 無邊框透明圓角桌面懸浮介面主程式 |
| `spotify_bridge.py` | 透過 Windows SMTC 讀取曲目／封面、透過 `pycaw` 控制 `Spotify.exe` 獨立音量 |
| `spotify_watcher.py` | 極輕量背景監聽服務，偵測 Spotify 開啟時自動拉起播放器 |
| `binding_utils.py` | Windows 單一實例鎖（Mutex）與開機啟動管理模組 |
| `啟動_Spotify迷你播放器.vbs` | 無終端機黑框的一鍵啟動腳本 |
| `首次安裝依賴.bat` | 新環境自動建立 `.venv` 並安裝套件 |
| `啟用_綁定Spotify自動啟動.bat` / `解除_綁定Spotify自動啟動.bat` | 一鍵開關與 Spotify 的自動啟動綁定 |
| `除錯啟動.bat` | 保留終端機視窗啟動，方便查看除錯訊息 |
