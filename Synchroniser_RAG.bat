@echo off
chcp 65001 >nul
echo Lancement de la synchronisation sens unique SharePoint -^> RAG Qdrant...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0sync_rag.ps1"
echo.
echo Termine. Consultez sync_rag.log pour le detail.
pause
