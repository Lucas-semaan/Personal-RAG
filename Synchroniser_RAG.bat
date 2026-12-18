@echo off
cd /d "%~dp0"
start "" /b "%~dp0.venv\Scripts\pythonw.exe" -m local_doc_rag.sync_engine --mode full
