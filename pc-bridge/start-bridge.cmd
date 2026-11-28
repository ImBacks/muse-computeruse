@echo off
rem FlaUI-MCP bridge launcher (v2.0) - runs in the interactive session via the
rem "flaui-mcp-bridge" logon scheduled task. Uses the real (non-junction)
rem uv-managed CPython path; the junction path fails with os error 448.
rem Redirects process stderr/stdout to bridge-stderr.log so it never collides
rem with bridge.py's own structured bridge.log.
cd /d %USERPROFILE%\FlaUI-MCP
"%USERPROFILE%\AppData\Roaming\uv\python\cpython-3.12.13-windows-x86_64-none\python.exe" bridge.py >> bridge-stderr.log 2>&1
