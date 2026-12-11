Option Explicit
Dim fso, scriptDir, psScript, shell, cmd, extraArgs, i, arg
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
psScript = fso.BuildPath(scriptDir, "open_architecture_dashboard.ps1")
extraArgs = ""
For i = 0 To WScript.Arguments.Count - 1
    arg = LCase(WScript.Arguments(i))
    If arg = "/nobrowser" Or arg = "-nobrowser" Then
        extraArgs = extraArgs & " -NoBrowser"
    ElseIf arg = "/norefresh" Or arg = "-norefresh" Then
        extraArgs = extraArgs & " -NoRefresh"
    ElseIf arg = "/nolauncher" Or arg = "-nolauncher" Then
        extraArgs = extraArgs & " -NoLauncher"
    ElseIf arg = "/notunnels" Or arg = "-notunnels" Then
        extraArgs = extraArgs & " -NoTunnels"
    End If
Next
Set shell = CreateObject("WScript.Shell")
cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & psScript & """" & extraArgs
shell.Run cmd, 0, False
