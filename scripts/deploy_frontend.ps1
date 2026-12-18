# Upload frontend/ to AWS Amplify Hosting (app winter-shift-handover, branch main).
# Run from the repo root after changing anything in frontend/:  .\scripts\deploy_frontend.ps1
$ErrorActionPreference = "Stop"
$AppId = "d1tuesire5nrii"
$Region = "ap-south-1"
$root = Split-Path -Parent $PSScriptRoot
$zip = Join-Path $env:TEMP "wsh-frontend.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path (Join-Path $root "frontend\*") -DestinationPath $zip

$d = aws amplify create-deployment --app-id $AppId --branch-name main --region $Region --output json | ConvertFrom-Json
Invoke-WebRequest -Uri $d.zipUploadUrl -Method Put -InFile $zip -ContentType "application/zip" -UseBasicParsing | Out-Null
aws amplify start-deployment --app-id $AppId --branch-name main --job-id $d.jobId --region $Region | Out-Null

do {
    Start-Sleep 5
    $status = aws amplify get-job --app-id $AppId --branch-name main --job-id $d.jobId --region $Region --query "job.summary.status" --output text
    Write-Host "Deployment: $status"
} while ($status -in @("PENDING", "RUNNING"))
Write-Host "Live at https://main.d1tuesire5nrii.amplifyapp.com"
