# Reset the LIVE demo data: delete everything in the DynamoDB table and reload the demo story.
# Run from the repo root:  .\scripts\reset_demo.ps1
# Needs: aws login done, and the .venv created (see README).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$table = aws cloudformation describe-stacks --stack-name winter-shift-handover --region ap-south-1 `
    --query "Stacks[0].Outputs[?OutputKey=='TableName'].OutputValue" --output text
if (-not $table) { throw "Could not find the table. Is the stack deployed and are you logged in (aws login)?" }

$answer = Read-Host "This deletes ALL issues in $table and reloads the demo data. Type yes to continue"
if ($answer -ne "yes") { Write-Host "Cancelled."; exit 1 }

$env:AWS_DEFAULT_REGION = "ap-south-1"
Push-Location (Join-Path $root "backend\src")
try {
    & (Join-Path $root ".venv\Scripts\python.exe") -m wsh.reset --yes --table $table
    if ($LASTEXITCODE -ne 0) { throw "reset failed" }
} finally {
    Pop-Location
}
# The live app caches learned place names for a few seconds; wait so the demo starts truly fresh.
Write-Host "Waiting 10 seconds for the live app to forget cached place names..."
Start-Sleep -Seconds 10
Write-Host "Ready: demo data reset. You can start recording." -ForegroundColor Green
