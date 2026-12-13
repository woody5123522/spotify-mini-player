Set WshShell = CreateObject("WScript.Shell")
Set FSO = CreateObject("Scripting.FileSystemObject")
BaseDir = FSO.GetParentFolderName(WScript.ScriptFullName)
PythonW = BaseDir & "\.venv\Scripts\pythonw.exe"
Script = BaseDir & "\mini_player.py"
WshShell.Run """" & PythonW & """ """ & Script & """", 0, False
