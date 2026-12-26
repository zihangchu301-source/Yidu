@echo off
chcp 65001 >nul
title Hy-MT3 local translation server
cd /d "%~dp0local-llm\llama"
echo Starting local translation server on http://127.0.0.1:8080/v1
echo Model: Hy-MT3-7B-IQ2  (OpenAI-compatible API)
echo Close this window to stop the server.
echo.
llama-server.exe -m "..\models\Hy-MT3-7B-IQ2.gguf" --host 127.0.0.1 --port 8080 -ngl 99 -c 8192 -ctk q8_0 -ctv q8_0 --alias Hy-MT3-7B-IQ2 -b 512 -ub 128 --poll 0 -cram 128 -t 4
