param(
    [Parameter(Mandatory = $true)]
    [string]$WinterRoot,
    [string]$ShortcutPath = "$env:USERPROFILE\Desktop\winter.lnk"
)

$resolved = (Resolve-Path $WinterRoot).Path
$cmdPath = Join-Path $resolved "winter.cmd"
if (-not (Test-Path $cmdPath)) {
    throw "Cannot find winter.cmd at $cmdPath"
}

$ws = New-Object -ComObject WScript.Shell
$sc = $ws.CreateShortcut($ShortcutPath)
$sc.TargetPath = "$env:SystemRoot\System32\cmd.exe"
$sc.Arguments = "/c `"$cmdPath`""
$sc.WorkingDirectory = $resolved
$sc.Save()
Write-Output "Updated shortcut $ShortcutPath -> $cmdPath"
