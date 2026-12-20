# Upload frontend/ to AWS Amplify Hosting (app winter-shift-handover, branch main).
# Run from the repo root after changing anything in frontend/:  .\scripts\deploy_frontend.ps1
$ErrorActionPreference = "Stop"
$AppId = "d1tuesire5nrii"
$Region = "ap-south-1"
$root = Split-Path -Parent $PSScriptRoot
$zip = Join-Path $env:TEMP "wsh-frontend.zip"
if (Test-Path $zip) { Remove-Item $zip }
# Copy the site to a temp folder and stamp asset links with a version, so browsers and the CDN
# never mix an old app.js with a new index.html.
$stage = Join-Path $env:TEMP "wsh-frontend-stage"
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
Copy-Item -Recurse (Join-Path $root "frontend") $stage
Remove-Item -Recurse -Force (Join-Path $stage "tests")  # page logic tests stay in the repo, not on the site
$version = Get-Date -Format "yyyyMMddHHmmss"
$utf8 = New-Object System.Text.UTF8Encoding($false)
$index = Join-Path $stage "index.html"
$html = [IO.File]::ReadAllText($index, $utf8)
foreach ($name in @("style.css", "config.js", "logic.js", "app.js")) {
    $base = [IO.Path]::GetFileNameWithoutExtension($name)
    $ext = [IO.Path]::GetExtension($name)
    $versioned = "$base.$version$ext"
    Rename-Item (Join-Path $stage $name) $versioned
    $html = $html.Replace("`"$name`"", "`"$versioned`"")
}
[IO.File]::WriteAllText($index, $html, $utf8)
Compress-Archive -Path (Join-Path $stage "*") -DestinationPath $zip

$d = aws amplify create-deployment --app-id $AppId --branch-name main --region $Region --output json | ConvertFrom-Json
Invoke-WebRequest -Uri $d.zipUploadUrl -Method Put -InFile $zip -ContentType "application/zip" -UseBasicParsing | Out-Null
aws amplify start-deployment --app-id $AppId --branch-name main --job-id $d.jobId --region $Region | Out-Null

do {
    Start-Sleep 5
    $status = aws amplify get-job --app-id $AppId --branch-name main --job-id $d.jobId --region $Region --query "job.summary.status" --output text
    Write-Host "Deployment: $status"
} while ($status -in @("PENDING", "RUNNING"))
Write-Host "Live at https://main.d1tuesire5nrii.amplifyapp.com"
