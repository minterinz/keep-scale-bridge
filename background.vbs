Dim here, cmd
here = Left(WScript.ScriptFullName, InStrRev(WScript.ScriptFullName, "\"))
cmd = "cmd.exe /c """ & here & "start.cmd"""
CreateObject("WScript.Shell").Run cmd, 0, False
