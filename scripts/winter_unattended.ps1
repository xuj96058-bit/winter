[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Install", "Uninstall", "Status")]
    [string]$Action,
    [ValidateRange(1, 3)]
    [int]$Workers = 1,
    [ValidateRange(1, 65535)]
    [int]$Port = 8766
)

$ErrorActionPreference = "Stop"
$winterRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $winterRoot "engine\.venv\Scripts\python.exe"
$script = Join-Path $PSScriptRoot "winter_supervisor.py"
$account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$arguments = '-I -B "' + $script + '" --port ' + $Port + ' --workers ' + $Workers
$hasher = [Security.Cryptography.SHA256]::Create()
try {
    $bytes = [Text.Encoding]::UTF8.GetBytes(($account + "|" + $winterRoot).ToLowerInvariant())
    $suffix = [BitConverter]::ToString($hasher.ComputeHash($bytes)).Replace("-", "").Substring(0, 12)
} finally {
    $hasher.Dispose()
}
$name = "WinterSupervisor-" + $suffix
$existing = Get-ScheduledTask -TaskPath "\" | Where-Object { $_.TaskName -eq $name }
if ($existing) {
    $steps = @($existing.Actions)
    $prefix = '-I -B "' + $script + '" --port '
    if (($steps.Count -ne 1) -or ($steps[0].Execute -ine $python) -or
        (-not ([string]$steps[0].Arguments).StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase))) {
        throw "Another program owns this task name. No change was made."
    }
}
if ($Action -eq "Status") {
    [PSCustomObject]@{
        Name = $name
        Installed = [bool]$existing
        State = if ($existing) { [string]$existing.State } else { "Missing" }
        Arguments = if ($existing) { $steps[0].Arguments } else { "" }
    }
    exit 0
}
if ($Action -eq "Uninstall") {
    if ($existing) {
        Unregister-ScheduledTask -TaskName $name -TaskPath "\" -Confirm:$false
    }
    Write-Output "No future logon trigger for $name. This command does not stop Winter."
    exit 0
}
foreach ($file in @($python, $script, (Join-Path $winterRoot "server.py"))) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "Missing required file $file" }
}
$taskAction = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $winterRoot
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5) -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -MultipleInstances IgnoreNew -StartWhenAvailable -Hidden
$spec = @{
    TaskName = $name
    TaskPath = "\"
    Description = "Winter local simulation supervisor. No broker or model credentials."
    Action = $taskAction
    Principal = $principal
    Trigger = $trigger
    Settings = $settings
}
if ($existing) {
    $spec.Force = $true
}
Register-ScheduledTask @spec | Out-Null
$verified = Get-ScheduledTask -TaskName $name -TaskPath "\"
if (($verified.Actions[0].Execute -ine $python) -or ($verified.Actions[0].Arguments -ne $arguments)) {
    throw "Scheduled task verification failed."
}
Write-Output "Installed and verified $name for the next login. Current services were not restarted."
