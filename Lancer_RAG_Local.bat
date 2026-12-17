@echo off
title RAG Local IFPC
cd /d "%~dp0"
"%~dp0.venv\Scripts\python.exe" -m local_doc_rag.web_app --open
if errorlevel 1 pause
