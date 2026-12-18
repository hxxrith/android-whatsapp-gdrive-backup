<#
.SYNOPSIS
  Installs rclone (via winget if missing) and configures a Google Drive remote named 'gdrive'.
#>
$ErrorActionPreference = "Stop"

$rclone = (Get-Command rclone -ErrorAction SilentlyContinue).Source
if (-not $rclone) {
    Write-Host "Installing rclone via winget..." -ForegroundColor Cyan
    winget install --id Rclone.Rclone -e --accept-source-agreements --accept-package-agreements
    $rclone = (Get-Command rclone -ErrorAction SilentlyContinue).Source
    if (-not $rclone) {
        $rclone = (Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Filter rclone.exe -ErrorAction SilentlyContinue | Select-Object -First 1).FullName
    }
}

if (-not $rclone) { throw "rclone.exe not found after install. Open a new terminal and retry." }

$remotes = & $rclone listremotes
if ($remotes -contains "gdrive:") {
    Write-Host "Remote 'gdrive:' already exists." -ForegroundColor Green
} else {
    Write-Host "Creating Google Drive remote 'gdrive:' (browser OAuth sign-in will open)..." -ForegroundColor Cyan
    & $rclone config create gdrive drive scope=drive.file
    if ($LASTEXITCODE -ne 0) { throw "rclone authorization failed." }
}
