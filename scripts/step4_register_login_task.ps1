param(
    [Parameter(Mandatory = $true)]
    [string]$WinterRoot,
    [string]$TaskName = "WinterBackgroundService"
)

$resolved = (Resolve-Path $WinterRoot).Path
$py = Join-Path $resolved "engine\.venv\Scripts\python.exe"
$server = Join-Path $resolved "server.py"
if (-not (Test-Path $py)) { throw "Missing virtualenv python: $py" }
if (-not (Test-Path $server)) { throw "Missing server.py: $server" }

$action = New-ScheduledTaskAction `
    -Execute $py `
    -Argument "-B `"$server`" --background" `
    -WorkingDirectory $resolved
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 5) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force
Write-Output "Registered login task '$TaskName' -> $py -B $server --background"
