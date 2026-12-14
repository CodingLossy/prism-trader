' 无黑框后台静默运行指定的 PowerShell 脚本
If WScript.Arguments.Count < 1 Then WScript.Quit 1

Dim shell, i, cmd
Set shell = CreateObject("WScript.Shell")
cmd = "powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & WScript.Arguments(0) & """"
For i = 1 To WScript.Arguments.Count - 1
    cmd = cmd & " """ & WScript.Arguments(i) & """"
Next

WScript.Quit shell.Run(cmd, 0, True)
