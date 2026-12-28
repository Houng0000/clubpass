@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在啟動 ClubPass 校園社團活動報名與 QR Code 簽到系統...
echo 系統將自動尋找可用埠並開啟瀏覽器畫面...
python app.py --open
pause
