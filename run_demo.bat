@echo off
rem Start CityPulse in demo mode (scripted replies, no AWS account needed)
cd /d "%~dp0app\CityPulseAgent"
set CITYPULSE_DEMO=1
if exist "%~dp0.venv\Scripts\python.exe" (set PY="%~dp0.venv\Scripts\python.exe") else (set PY=python)
start "" http://localhost:8080
%PY% main.py
