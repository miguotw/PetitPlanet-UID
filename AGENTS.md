# PetitPlanet-Zero 專案指引

- 以 `docs/SPECIFICATION.md` 為專案規格。從 `docs/DEVELOPMENT_PLAN.md` 與 `docs/TODO.md` 確認目前階段。
- 使用 Windows 原生環境與 Python 3.12。套件版本與預設擷取後端由 Phase 0 實測決定，結果記入 `docs/DECISIONS.md`。
- 先用 Mock Client、畫面重播與虛構憑證開發及驗證。正式客戶端的自動操作限已確認的官方登入流程，須先確認適用條款與畫面證據。進服、排隊及建立角色由使用者操作。
- 自動登入預設停用。實際帳密只由使用者填在本機 `.env`，相關畫面與資料依規格的隱私限制處理。
- FSM 與 OCR、GUI 分離。注入可替換的輸入與時間介面，讓停止、逾時與有限重試可離線驗證。
- 每階段更新測試結果及文件，清楚標示模擬與實機驗收的範圍。
