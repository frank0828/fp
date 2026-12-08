' Fupan platform - silent launcher (intended for Task Scheduler "at logon").
'
' Why: the portal (node fupan\server.js) used to be started by hand. After a
' reboot / logoff nobody starts it again, so http://127.0.0.1:1239 stops
' answering and the xuangu page shows "load timeout".
'
' This script only starts the portal. pyapi (127.0.0.1:5100) is auto-started by
' the portal itself (see ensurePy() in fupan/server.js), so there is no need to
' launch a second process here.
'
' Safe to run when the portal is already up: the new instance fails with
' EADDRINUSE and exits, the running one is left untouched.
Option Explicit

Dim fso, sh, base, nodePath, pf

Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")

base = fso.GetParentFolderName(WScript.ScriptFullName)
If Not fso.FileExists(fso.BuildPath(base, "fupan\server.js")) Then WScript.Quit 1
sh.CurrentDirectory = base

' Prefer the standard Node.js install; fall back to PATH lookup.
nodePath = "node"
pf = sh.ExpandEnvironmentStrings("%ProgramFiles%")
If fso.FileExists(pf & "\nodejs\node.exe") Then
    nodePath = pf & "\nodejs\node.exe"
ElseIf fso.FileExists(pf & " (x86)\nodejs\node.exe") Then
    nodePath = pf & " (x86)\nodejs\node.exe"
End If

' 0 = hidden window, False = do not wait for exit.
sh.Run """" & nodePath & """ fupan\server.js 1239", 0, False
