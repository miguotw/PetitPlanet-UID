# PetitPlanet-UID

《星布谷地》Asia 區服的 Windows 自動進服工具。程式擷取遊戲視窗、辨識目前畫面，並操作已確認的「開始遊戲」和打勾按鈕。UID 由遊戲分配。程式在確認已進入遊戲後停止本輪監測。

> **自動登入已棄用。** 正式流程沿用遊戲客戶端既有的登入狀態。請先自行登入，無需在 `.env` 填寫帳密。遇到登入或驗證畫面時，程式會暫停自動操作並提示人工處理。介面的「模擬登入」僅供開發測試，使用虛構資料與 Mock Client。

> 對，這是 Vibe Coding 來的

## 安裝與啟動

需要 **Windows 桌面環境、Python 3.14** 與已安裝的《星布谷地》PC 客戶端。專案在 Windows 11 驗證。在專案根目錄開啟 PowerShell，建立虛擬環境並安裝桌面版。

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[desktop]'
```

用下面的命令啟動桌面版，並將 `--exe` 的值換成實際的遊戲安裝路徑。若 Windows 顯示 UAC 提示，請核准桌面版以系統管理員權限執行。

```powershell
.\.venv\Scripts\python.exe -m petitplanet_zero.gui `
  --title 'PetitPlanet' `
  --exe 'C:\Program Files\HoYoPlay\games\Petit Planet Game\PetitPlanet.exe' `
  --config config/roi.asia.prelaunch.yaml `
  --states config/states.asia.prelaunch.yaml
```

也可省略啟動參數，在介面選擇遊戲 EXE 與兩份 Asia 設定。ROI 設定與狀態規則會顯示完整路徑。命令列傳入的相對路徑以專案根目錄為基準。

## 開始監測

- **現在開始**：按「開始監測」。已有遊戲視窗時，程式會從目前畫面接續。遊戲已關閉時，程式會先啟動遊戲。手動開始會取消尚未觸發的排程。
- **按排程開始**：載入排程後按「啟用排程」，並保持桌面版開啟。[範例排程](config/schedule.example.yaml) 設為 **2026-12-04 06:00** 開始監測、**09:00** 表定開服（UTC+8）。到監測時間後，程式一旦辨識到前景的「開始遊戲」便會嘗試點擊。表定開服前會持續重試，表定開服後另計最多 5 次開始遊戲嘗試。
- **暫停或停止**：可用介面上的按鈕控制監測。要中止監測與待執行排程，按 **Ctrl+Alt+F11** 或點「緊急停止」。事件日誌會捲動到最新一筆。

程式會嘗試將已確認的遊戲視窗切到前景。Windows 若暫時拒絕切換，程式會等遊戲取得焦點再點擊。點完彈窗後，程式依下一個已辨識畫面接續。出現進度條時會等候，回到主畫面便重新辨識「開始遊戲」。遊戲程序或視窗重建後，程式會核對目標並重新擷取。

## 設定

| 檔案 | 用途 |
| --- | --- |
| [roi.asia.prelaunch.yaml](config/roi.asia.prelaunch.yaml) | Asia 客戶端的辨識區域 |
| [states.asia.prelaunch.yaml](config/states.asia.prelaunch.yaml) | 主畫面、未開服提示、登入提示、確認彈窗與進度條的判定 |
| [schedule.example.yaml](config/schedule.example.yaml) | 開始監測時間、表定開服時間與 UTC 偏移 |
| [auto-entry.yaml](config/auto-entry.yaml) | 重試冷卻與首次點擊延遲，桌面版啟動時自動載入 |

目前冷卻基準是 **10 秒**，每輪隨機加減最多 **2 秒**，實際冷卻為 **8 至 12 秒**。首次點擊「開始遊戲」另有 **0 至 200 毫秒**的延遲。修改 `auto-entry.yaml` 後，請重新開啟桌面版。

每次由程式自動啟動或重啟遊戲時，會套用 **顯示器 1、1280 × 720 視窗模式**及固定的啟動位置設定。若找到可辨識的遊戲內解析度設定，也會一併更新，避免 Unity 啟動畫面載入後跳回上次選擇的尺寸。

## 驗收範圍

- **正式客戶端**已驗證從儲存的 1600 × 900 透過自動啟動入口恢復為 1280 × 720，載入後的三次量測均維持該尺寸。
- **Mock Client 與離線重播**已涵蓋確認彈窗、進度條、重連、異常退出和緊急停止。正式開服更新流程的完整端到端驗收仍待完成。
- **目前提供的 Asia 規則尚無正式排隊及進服成功辨識。** 若前景畫面持續被判為未知，滿 60 秒可能觸發遊戲重啟。在這些規則驗收前，請有人看守。畫面已進入排隊或遊戲時，可用緊急停止保留當前畫面。

## 開發測試

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[simulation]'
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe tools/replay.py
```

如有已清理的實機截圖與錄影，可用 `tools/replay.py --acceptance --samples-dir <資料夾>` 重跑 Asia 樣本驗收。公開儲存庫不包含實機樣本。

更多資訊見 [開發規格](docs/SPECIFICATION.md)、[架構](docs/ARCHITECTURE.md)、[設計決策](docs/DECISIONS.md) 與 [待辦](docs/TODO.md)。
