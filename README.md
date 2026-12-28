# ClubPass｜校園社團活動報名與 QR Code 簽到系統

> **線上免熱點體驗網址（GitHub Pages）**：https://houng0000.github.io/clubpass/

## 系統特色
- **免熱點跨裝置點名**：手機掃描「手機掃碼報名入口」直接以 4G/5G 報名並領取**內建防偽簽章的 QR Code 電子票券**，筆電鏡頭一掃即可自動驗證簽章、同步名單並核銷入場。
- **完整防弊攔截**：名額上限 1–500 人自動鎖額防超收、未繳費禁止簽到（附一鍵現場補繳放行）、重複掃碼顯示原簽到時間攔截、偽造假票拒絕入場。
- **課外組時數認證與報表**：未簽到自動阻擋核發時數、支援批次核發與匯出 Excel 相容 UTF-8 BOM CSV。
- **Python FastAPI + SQLite + Pytest**：保留完整後端伺服器與 15 項自動化單元／整合測試。

## 本機執行 Python 版
```bash
python -m pytest test_club_system.py -v
python app.py --open
```
