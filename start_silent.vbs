Option Explicit

Dim fso, shell, procEnv, rootDir, cfgPath, cfgFile, line, eqPos, homeDir
Dim pywExe, venvPyw, venvSite, runPy, cmd

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
Set procEnv = shell.Environment("PROCESS")

rootDir = fso.GetParentFolderName(WScript.ScriptFullName)
cfgPath = fso.BuildPath(rootDir, ".venv\pyvenv.cfg")
venvPyw = fso.BuildPath(rootDir, ".venv\Scripts\pythonw.exe")
venvSite = fso.BuildPath(rootDir, ".venv\Lib\site-packages")
runPy = fso.BuildPath(rootDir, "run.py")
pywExe = ""

If fso.FileExists(cfgPath) Then
    Set cfgFile = fso.OpenTextFile(cfgPath, 1, False)
    Do While Not cfgFile.AtEndOfStream
        line = Trim(cfgFile.ReadLine())
        If LCase(Left(line, 4)) = "home" Then
            eqPos = InStr(line, "=")
            If eqPos > 0 Then
                homeDir = Trim(Mid(line, eqPos + 1))
                If fso.FileExists(fso.BuildPath(homeDir, "pythonw.exe")) Then
                    pywExe = fso.BuildPath(homeDir, "pythonw.exe")
                    Exit Do
                End If
            End If
        End If
    Loop
    cfgFile.Close
End If

If pywExe = "" And fso.FileExists(venvPyw) Then
    pywExe = venvPyw
End If

If pywExe = "" Then
    pywExe = "pythonw.exe"
End If

If fso.FolderExists(venvSite) Then
    procEnv("PYTHONPATH") = venvSite
End If
procEnv("PYTHONUTF8") = "1"

cmd = """" & pywExe & """ """ & runPy & """"
shell.CurrentDirectory = rootDir
shell.Run cmd, 0, False
