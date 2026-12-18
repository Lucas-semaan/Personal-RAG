Set fso = CreateObject("Scripting.FileSystemObject")
BaseDir = fso.GetParentFolderName(WScript.ScriptFullName)
Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = BaseDir
WshShell.Run """" & BaseDir & "\.venv\Scripts\pythonw.exe"" -m local_doc_rag.web_app --open --app --tray", 0, False
