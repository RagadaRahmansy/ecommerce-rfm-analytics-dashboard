@echo off
title LakeForge Modern Data Stack Control Plane
echo ============================================================
echo   LakeForge MDS Lakehouse — Starting API + Control Plane UI
echo ============================================================
echo.
start "LakeForge API (FastAPI + DuckDB)" cmd /k "cd /d %~dp0backend && ..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload"
timeout /t 3 /nobreak >nul
start "LakeForge Control Plane UI (Vite)" cmd /k "cd /d %~dp0frontend && npm run dev"
echo.
echo   API Docs : http://127.0.0.1:8000/docs
echo   Web UI   : http://localhost:5173
echo.
