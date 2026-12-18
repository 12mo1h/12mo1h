# Starts Retro AI + the Discord bot, hidden, restarting each if it crashes.
# Settings come from %USERPROFILE%\.retro-ai\autostart.env  (KEY=VALUE per line, never committed):
#   RETRO_AI_DIR=C:\path\to\12mo1h\retro-ai
#   RETRO_BOT_DIR=C:\path\to\bot
#   (plus any env var: RETRO_WEB_PASSWORD, RETRO_OWNER_ID, RETRO_AI_KEY, ...)
$cfg = Join-Path $env:USERPROFILE ".retro-ai\autostart.env"
if (-not (Test-Path $cfg)) { exit 1 }
Get-Content $cfg -Encoding UTF8 | ForEach-Object {
  if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') { Set-Item "env:$($Matches[1])" $Matches[2].Trim() }
}
$py = if ($env:RETRO_BOT_PYTHON) { $env:RETRO_BOT_PYTHON } else { "python" }
function Keep($dir, $script, $name) {
  Start-Job -Name $name -ArgumentList $dir, $script, $py -ScriptBlock {
    param($d, $s, $p)
    Set-Location $d
    while ($true) { & $p -u $s *>> (Join-Path $env:USERPROFILE ".retro-ai\$s.log"); Start-Sleep 10 }
  } | Out-Null
}
# Ollama normally starts itself with Windows; start it only if missing.
if (-not (Get-Process ollama -ErrorAction SilentlyContinue)) { Start-Process ollama -ArgumentList "serve" -WindowStyle Hidden -ErrorAction SilentlyContinue }
Keep $env:RETRO_AI_DIR "web.py" "retro-ai"
Start-Sleep 5
if ($env:RETRO_BOT_DIR) { Keep $env:RETRO_BOT_DIR "run_discord.py" "retro-bot" }
while ($true) { Start-Sleep 3600 }
