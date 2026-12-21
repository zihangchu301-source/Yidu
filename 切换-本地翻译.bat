@echo off
chcp 65001 >nul
cd /d D:/EPUBReader
copy /y config.local.ini config.ini >nul
echo [1/3] config.ini -> local model
start "" /min "D:/EPUBReader/local-llm/llama/llama-server.exe" -m "D:/EPUBReader/local-llm/models/Hy-MT3-7B-IQ2.gguf" --host 127.0.0.1 --port 8080 -ngl 99 -c 8192 -ctk q8_0 -ctv q8_0 --alias Hy-MT3-7B-IQ2
echo [2/3] local server starting (port 8080)...
timeout /t 10 >nul
taskkill /f /im EPUBReader.exe >nul 2>&1
start "" "D:/EPUBReader/EPUBReader.exe"
echo [3/3] reader restarted with local translation
timeout /t 3 >nul
