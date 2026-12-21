@echo off
chcp 65001 >nul
cd /d D:/EPUBReader
copy /y config.deepseek.ini config.ini >nul
echo config.ini -> DeepSeek cloud
taskkill /f /im EPUBReader.exe >nul 2>&1
start "" "D:/EPUBReader/EPUBReader.exe"
timeout /t 3 >nul
