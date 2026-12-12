param(
    [Parameter(Mandatory = $true)]
    [string]$WinterRoot,
    [string]$TaskName = "WinterBackgroundService",
    [ValidateRange(1, 3)]
    [int]$Workers = 1
)

$ErrorActionPreference = "Stop"
$resolved = (Resolve-Path -LiteralPath $WinterRoot).Path
$py = Join-Path $resolved "engine\.venv\Scripts\python.exe"
$server = Join-Path $resolved "server.py"
if (-not (Test-Path -LiteralPath $py -PathType Leaf)) { throw "Missing virtualenv python: $py" }
if (-not (Test-Path -LiteralPath $server -PathType Leaf)) { throw "Missing server.py: $server" }

$action = New-ScheduledTaskAction `
    -Execute $py `
    -Argument "-B `"$server`" --background --workers $Workers" `
    -WorkingDirectory $resolved
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 5) `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force
Write-Output "Registered login task '$TaskName' -> $py -B $server --background --workers $Workers"
