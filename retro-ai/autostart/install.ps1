# One-time: makes Retro AI + the bot start by themselves when you log in to Windows.
# Run in PowerShell:  powershell -ExecutionPolicy Bypass -File install.ps1
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$dir = Join-Path $env:USERPROFILE ".retro-ai"
New-Item -ItemType Directory -Force $dir | Out-Null
$cfg = Join-Path $dir "autostart.env"
if (-not (Test-Path $cfg)) {
  $ai = Split-Path -Parent $here
  $bot = Read-Host "Full path of the bot folder (empty = no bot)"
  "RETRO_AI_DIR=$ai`nRETRO_BOT_DIR=$bot" | Set-Content $cfg -Encoding UTF8
  Write-Host "Created $cfg - add your secrets there (RETRO_OWNER_ID, RETRO_AI_KEY, DISCORD_TOKEN...). It stays on this PC only."
}
$cmd = "powershell.exe -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$(Join-Path $here 'start-retro.ps1')`""
$a = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-WindowStyle Hidden -ExecutionPolicy Bypass -File `"$(Join-Path $here 'start-retro.ps1')`""
$t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
Register-ScheduledTask -TaskName "RetroAI" -Action $a -Trigger $t -Settings $s -Force | Out-Null
Start-ScheduledTask -TaskName "RetroAI"
Write-Host "Done. Retro AI starts at every login. Logs: $dir. Remove with: Unregister-ScheduledTask RetroAI"
