# PetitPlanet-Zero

PetitPlanet-Zero 是開發中的《星布谷地》Windows 自動進服工具。第一版沿用客戶端既有登入工作階段，依歷史流程與客戶端畫面完成開始遊戲、確認更新及更新後進服。確認進入遊戲即結束本輪，目的是盡可能早地讓遊戲分配 UID。

開發環境為 Windows 11 與 Python 3.14。本機可用 Python 3.14.0，可執行 `py -3.14 -m venv .venv` 建立專案虛擬環境。OCR 僅支援繁體中文。`.env.example` 為空白設定範本，自動登入預設關閉。

## Phase 1 擷取與辨識

在專案目錄安裝相依套件。用測試視窗的完整標題與擁有該視窗的程序 PID 啟動診斷，並依測試視窗調整 `config/roi.example.yaml` 的 ROI。下面的標題和 PID 為範例。

```powershell
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m petitplanet_zero.main --title 'Mock Window' --pid 1234 --config config/roi.example.yaml --states config/states.example.yaml --samples 20
```

移除 `--samples` 可持續監測。按 `Ctrl+Alt+F11` 從 Windows 桌面緊急停止，或於終端按 `Ctrl+C` 結束。ROI 以客戶區的 `x, y, width, height` 比例設定。可個別設定 OCR 信心門檻、畫面變化門檻與模板。模板路徑相對於 YAML。

`--states` 指定含 ROI 名稱、候選文字或模板、確認影格數及連線逾時的狀態設定。文字在正規化後完整比對指定 ROI。範例使用合成提示。`READY` 至少需要連續兩幀明確開服證據，每輪只輸出一次 `notification state=READY`。終端日誌含毫秒時間、狀態轉移與通知事件。可加 `--verbose` 查看每次取樣耗時與觀測數，省略 `--states` 則進入擷取與辨識診斷模式。

MSS 擷取桌面像素，測試時請讓目標視窗完整顯示，並避免其他視窗遮擋。

## Phase 1 登入恢復模擬

```powershell
.\.venv\Scripts\python.exe -m petitplanet_zero.auth.mock --scenario retry
```

`--scenario` 可選 `startup`、`expired`、`retry` 或 `mfa`。模擬命令以程式內的虛構資料測試 `.env` 載入器，由同一程序的 Mock Client 接收輸入。正式遊戲監測目前維持被動。使用者可按同一組全域快捷鍵停止模擬，終端會記錄 `STOPPED`。

使用 `--scenario entry` 可驗證首次開始遊戲、更新確認、更新後重連及成功進入遊戲。可加 `--resume-from confirm-dialog` 從確認彈窗開始，或用 `--resume-from queue` 從排隊開始。完整可選節點可用 `--help` 查看。開服現場驗收暫緩。

## Phase 1 離線驗收

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[simulation]'
.\.venv\Scripts\python.exe tools/mock_client.py
```

Mock Client 的下拉選單可切換未開服、「開始遊戲」、更新、開服、排隊和登入等合成畫面。要測試實際的 MSS 擷取，在另一個終端執行上面的監測命令，將標題改為 `PetitPlanet-Zero Mock Client`，PID 換成 Mock Client 顯示的數字。

```powershell
.\.venv\Scripts\python.exe tools/replay.py
.\.venv\Scripts\python.exe -m pytest -q
```

重播預設跑三組合成情境，使用正式監測流程的 ROI、OCR 與 FSM，並比對預期的狀態序列和開服通知次數。可加 `--scenario opening` 單獨驗收開服流程。使用自備的離線畫面時，先遮蔽個資，再用 `--manifest` 指定 JSON 檔，並透過 `--config`、`--states` 提供對應規則。圖片路徑相對於 JSON 檔，每次重複代表一個取樣間隔，`unavailable` 用於模擬擷取中斷。

```json
[
  {"image": "closed.png", "repeat": 2},
  {"unavailable": true},
  {"image": "ready.png", "repeat": 2}
]
```

## Phase 2 桌面主介面

桌面版以 Windows 系統管理員權限啟動。從一般權限開啟時，Windows 會顯示 UAC 詢問。核准後，程式會保留原本的命令列參數與工作目錄。

在專案根目錄安裝桌面依賴並啟動。

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[desktop]'
.\.venv\Scripts\python.exe -m petitplanet_zero.gui
```

在桌面版填入完整視窗標題及遊戲 EXE 路徑，選擇辨識設定後按「開始監測」。若要以 Mock Client 的 PID 測試擷取，使用前面的命令列診斷流程。

桌面版的 ROI 設定與狀態規則預設從專案的 `config` 資料夾載入。欄位會顯示完整路徑，可用「瀏覽」更換檔案。若以命令列傳入相對路徑，程式會以專案根目錄為基準解析。

主介面提供暫停、繼續和停止，並顯示 FSM、擷取 FPS、擷取耗時、最近一次有執行辨識的處理耗時、運行時間、系統時間與事件日誌。OCR 欄位只顯示公開狀態規則命中的詞與信心值。事件日誌每次新增時會捲到最新一筆，通知事件可用來確認狀態規則是否觸發。

### 安全預覽與 ROI 編輯

1. 在開始監測前勾選「顯示公開狀態即時預覽」，再讓目標視窗取得焦點。預覽以客戶區比例標出已確認的公開文字位置。登入、未知畫面、失焦、暫停和停止時，預覽會清除。
2. 點「ROI 編輯」載入現有 YAML。最近一次已確認的公開版面可用於框選。要比對實際像素或測試辨識，請載入已清理的本機客戶區圖片。圖片包含標題列或視窗邊框時，先裁掉這些部分，以免 ROI 比例偏移。
3. 選擇既有區域或「新增區域」，拖曳框選、輸入名稱並設定 OCR 信心門檻。使用「測試辨識」查看本機樣本中的文字、模板命中及信心值。
4. 儲存 YAML 後，主介面會將該檔選為下次啟動監測的 ROI 設定。若更名的 ROI 被狀態規則引用，需先同步調整規則。從範例另存時預設使用 Git 忽略的 `roi.local.yaml`。

### 排程與開服倒數

「排程與開服倒數」預載 `config/schedule.example.yaml` 的規劃時間。2026-12-04 06:00 開始監測，09:00 表定開服，皆為 UTC+8。倒數依表定時間計算，畫面上的開服偵測仍由監測器判斷。

填好視窗標題與遊戲 EXE 路徑，再選擇辨識設定，點「啟用排程」並保持程式開啟。到點會啟動一輪監測。如果 Windows 休眠，程式會在恢復後檢查是否已到時間。等待期間可取消排程後修改目標，也可直接手動開始並取消待執行的排程。關閉程式會取消排程。已過的監測時間仍可手動開始。

要改日期、時間或固定 UTC 偏移，可另存 YAML，從「載入排程」選取，或在啟動時加上 `--schedule`。載入設定後需手動啟用排程。

### 登入狀態面板

「登入狀態」顯示專案 `.env` 的啟用及欄位完整狀態。編輯本機 `.env` 後，可點「重新讀取設定」。監測器辨識到登入、工作階段失效或驗證提示時，會顯示對應的人工處理提示。

選擇「啟動時需要登入」、「工作階段失效」、「登入失敗後重試」或「多因素驗證接管」，再點「模擬登入」。模擬將虛構憑證送給程序內的 Mock Client。面板顯示本次失敗計數、冷卻剩餘時間，以及本次開啟程式後最近一次的模擬成功時間。「停止模擬」會取消待送輸入與重試。

預設最多提交 2 次（首次加 1 次重試），冷卻 5 秒。可從 `config/login.example.yaml` 複製設定並用 `--login-policy` 載入。

```powershell
.\.venv\Scripts\python.exe -m petitplanet_zero.gui --login-policy config/login.example.yaml
```

### 桌面通知與音效

在事件日誌上方可分別開關「Windows 桌面通知」和「本機提示音」。兩者預設開啟，可用「測試通知」試播目前選擇的管道。

疑似開服、排隊、目標視窗無法擷取、異常與人工接管等狀態會發出提示。疑似開服每輪只提醒一次，持續的擷取中斷也只提醒一次。登入模擬的通知標題會標示「模擬」。Windows 可能依系統設定抑制橫幅或聲音，狀態與事件仍可在程式內查看。

### 全域緊急停止

在 Windows 桌面按 `Ctrl+Alt+F11`，或點主視窗上方的「緊急停止」，可停止監測、取消待執行排程，以及中止模擬登入與冷卻重試。即使另一個程式在前景，全域快捷鍵仍可觸發。畫面與事件日誌會顯示停止結果。要再次運行，請重新開始監測、啟用排程或啟動模擬。

若快捷鍵已遭占用或 Windows 無法註冊，事件日誌會顯示 Win32 錯誤碼，可使用畫面上的「緊急停止」。

### Windows 桌面端到端驗收

在 Windows 互動桌面與專案根目錄執行下列命令。需要已安裝的 `simulation` 相依套件和 Windows 的 .NET Framework 64 位元 C# 編譯器。測試會開啟隔離的 Mock Client 與監測器，切換視窗焦點並使用 Windows 輸入。執行前可關閉占用 `Ctrl+Alt+F11` 的其他監測器，執行期間讓測試視窗保持可見。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 tools/test_desktop_entry.py
```

用 `--scenario entry`、`--scenario emergency` 或 `--scenario recovery` 可單獨驗收。異常恢復會等待真的 60 秒。測試遊戲的畫面、排程與 EXE 在 `.temp` 的隔離資料夾產生，結束時清理。

## Phase 3 Asia 開服前辨識

在桌面介面選用 `config/roi.asia.prelaunch.yaml` 與 `config/states.asia.prelaunch.yaml`。這組設定已用 1280 × 720 的客戶區截圖及錄影離線驗證，可辨識未開服提示、兩種登入畫面、校驗進度條及同時顯示 `Asia` 和「開始遊戲」的 `HOME` 主畫面。進度條以像素辨識，連續兩次取樣確認後顯示 `PROGRESS` 與估算百分比。正式客戶端的 `READY` 條件及其他畫面尺寸仍待驗證。

請填入視窗標題 `PetitPlanet` 與完整 EXE 路徑，供程式在遊戲程序啟動或重開後接回。下列命令可預填桌面介面，以實際安裝位置為準。

```powershell
.\.venv\Scripts\python.exe -m petitplanet_zero.gui --title 'PetitPlanet' --exe 'C:\Program Files\HoYoPlay\games\Petit Planet Game\PetitPlanet.exe' --config config/roi.asia.prelaunch.yaml --states config/states.asia.prelaunch.yaml
```

當完整標題和路徑只匹配一個視窗時，監測自動接回。若有多個符合的視窗，或同名視窗的程序路徑無法確認，程式會暫停擷取並顯示原因。命令列監測器 `petitplanet_zero.main` 也接受 `--exe`。

桌面版從手動或排程開始監測時，一律啟用自動進服與異常重啟。程式沿用目前的遊戲登入狀態，需重新登入時會提示人工處理。監測開始後會嘗試將已確認的遊戲視窗切到前景，最小化時會先要求還原。確認遊戲在前景並重新辨識主畫面後，就嘗試點選「開始遊戲」。若 Windows 暫時拒絕前景切換，程式會記錄原因並繼續嘗試切換，等遊戲取得焦點後才點擊。遇到未開服提示時，關閉提示、等候至少 5 秒，再確認主畫面並重試。表定開服前持續嘗試，表定開服後另外最多嘗試 5 次。若提前識別到開服流程，立即接續。進度與按鈕操作均根據目前擷取到的畫面。

桌面版啟動時會自動載入 `config/auto-entry.yaml`。手動開始和排程開始共用這份設定，修改後請重新開啟桌面版。設定值皆以毫秒為單位。

```yaml
retry_cooldown_ms: 5500
retry_jitter_ms: 500
start_delay_max_ms: 200
```

此設定讓每輪重試在冷卻基準上加上一次介於 −500 至 +500 毫秒的隨機值，實際冷卻為 5 至 6 秒。首次點擊「開始遊戲」前另等候 0 至 200 毫秒，送出前會重新辨識。隨機值設為 `0` 即停用該項浮動。重試冷卻的下限須維持 5 秒。檔案無法載入或數值不合法時，自動進服的啟動會顯示設定錯誤。點擊座標會在已辨識控制項的中央區域取樣，只有中心點資料時沿用中心點。

點選打勾後，程式依下一個已辨識畫面接續。新的打勾彈窗會再次確認，進度條或排隊會等候，回到主畫面會重新辨識並點選「開始遊戲」。若指定 EXE 連續 3 秒無程序，程式會嘗試以管理員身分重新啟動。更新期間等候 10 秒，讓客戶端有時間自行重啟。視窗或程序恢復後會重新擷取畫面。前景遊戲畫面連續 60 秒無法辨識時，會重新核對 EXE、PID 與程序身分後終止並重啟。要手動關閉遊戲，請先停止自動進服。正式 `IN_GAME` 外觀仍待校準，所附 Asia 開服前設定只涵蓋目前有樣本的畫面。

每次由 PetitPlanet-Zero 自動啟動 `PetitPlanet.exe` 前，包含異常退出後重啟，會把遊戲的視窗設定寫為顯示器 1、1280 × 720 視窗模式、位置 `(100, 100)`，再以 Unity 的顯示參數啟動。若寫入失敗，事件日誌會顯示原因並稍後重試。

若遊戲已儲存可辨識的內部解析度設定，啟動前也會同步更新其中的解析度項目，避免載入後回到上次在遊戲內選的尺寸。

### Asia 固定離線驗收

在專案根目錄執行。預設從 `.temp/client-samples` 讀取 `002.png`、`003.png`、`005.png` 與 `2026-12-02 001011.mp4`。來源在其他位置時可用 `--samples-dir` 指定資料夾。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 tools/replay.py --acceptance
```

案例與預期結果定義於 `config/replay.asia.prelaunch.yaml`。工具比對狀態順序、打勾按鈕位置及 `READY` 通知次數。四個案例涵蓋未開服提示、中央確認彈窗、只有校驗進度條和錄影片段。工具在記憶體裁切客戶區與遮蔽錄影中的帳號提示區，只輸出驗收摘要。全部相符回傳 `0`，結果不符回傳 `1`，樣本缺失或設定無效回傳 `2`。

## 專案文件

- [開發規格](docs/SPECIFICATION.md)
- [架構](docs/ARCHITECTURE.md)
- [開發計畫](docs/DEVELOPMENT_PLAN.md)
- [設計決策](docs/DECISIONS.md)
- [待辦](docs/TODO.md)
