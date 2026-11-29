' Hidden launcher for the FlaUI-MCP bridge.
' Runs start-bridge.cmd in a completely hidden console (window style 0),
' so no terminal window ever appears on the desktop at logon or on manual
' start. All bridge behaviour is unchanged: start-bridge.cmd still does
' the cd, the real-path pythonw/python invocation and the
' bridge-stderr.log redirection; bridge.py keeps its own bridge.log.
' The scheduled task "flaui-mcp-bridge" runs:
'   wscript.exe "%USERPROFILE%\FlaUI-MCP\run-hidden.vbs"
Set sh = CreateObject("WScript.Shell")
dir = sh.ExpandEnvironmentStrings("%USERPROFILE%") & "\FlaUI-MCP"
sh.CurrentDirectory = dir
sh.Run "cmd /c """ & dir & "\start-bridge.cmd""", 0, False
