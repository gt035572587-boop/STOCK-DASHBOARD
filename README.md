# 台美股分析儀表板（每天自動更新）

每個交易日晚上 22:40（台灣時間），GitHub 會自動執行 `fetch.py`：
從 FinMind、FRED 抓最新資料，存成 `docs/data.json`，再更新網頁。
手機打開網址就能看到最新的風險燈號、技術指標、籌碼、選股和 AI 評分。

## 檔案說明

| 檔案 | 用途 |
|---|---|
| `docs/index.html` | 網頁本體 |
| `fetch.py` | 每天抓資料的程式 |
| `config.json` | 要追蹤的股票、ETF、台灣經濟數據、公布日期（可自己改） |
| `.github/workflows/update.yml` | 每天自動執行的排程 |

## 第一次設定

1. **上傳檔案**：用 GitHub Desktop 把整個資料夾放進 `stock-dashboard` 倉庫，再按 Commit、Push。
2. **金鑰**：`FINMIND_TOKEN` 已經放在 Settings → Secrets and variables → Actions。
3. **把倉庫改成公開（Public）**：免費帳號只有公開倉庫才能用 GitHub Pages。
   Settings → 最下面 Danger Zone → Change visibility → Public。
   金鑰放在 Secrets 裡，改成公開也不會被看到。
4. **開啟網頁**：Settings → Pages → Source 選 **GitHub Actions**。
5. **第一次執行**：上方 Actions → 「每日更新股票資料」→ Run workflow。
   跑完（約 3–5 分鐘）後，Settings → Pages 會顯示網址，
   像 `https://你的帳號.github.io/stock-dashboard/`。

## 手機通知（選用，用 Telegram）

1. Telegram 搜尋 `@BotFather`，輸入 `/newbot`，照指示取名，會拿到一串 bot token。
2. 先傳任何一句話給你的新機器人，再用瀏覽器開
   `https://api.telegram.org/bot<你的token>/getUpdates`，找到 `"chat":{"id":數字}`，那個數字就是 chat id。
3. 在 GitHub Secrets 新增 `TELEGRAM_BOT_TOKEN` 和 `TELEGRAM_CHAT_ID`。

設定好以後，自動選股符合條件（外資連買 3 天、投信連買 3 天、站上季線、量增、融資未暴增），
或重要數據在 3 天內公布，就會推播到手機。

## 資料來源與限制

- **免費可用**：台股與美股股價、三大法人、個股融資融券、大盤融資融券、外資期貨未平倉、
  台指期夜盤、選擇權 P/C 比、匯率、ETF 規模與資金流；FRED 的 VIX、美國 10 年債、CPI、PPI、非農、聯邦利率。
- **需要 FinMind 付費方案**：千張大戶、董監持股、券商分點、融資維持率、ETF 受益人數。
  沒有權限時網頁會顯示「需要付費方案」，其餘功能照常。
- **沒有免費來源**：ETF 折溢價、成長股權重；台灣出口、PMI、景氣燈號要手動填在 `config.json`。
- FinMind 與交易所資料多半限個人使用；若要公開分享或商業使用，請先確認授權條款。

本工具僅供學習參考，不構成投資建議。
