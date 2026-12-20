# Build and deploy the backend (API Gateway + Lambda + DynamoDB) with SAM.
# Run from anywhere:  .\scripts\deploy_backend.ps1
# Builds in %TEMP% because OneDrive locks files in the Desktop folder during a build.
$ErrorActionPreference = "Stop"
$env:SAM_CLI_TELEMETRY = "0"
$root = Split-Path -Parent $PSScriptRoot
$buildDir = Join-Path $env:TEMP "wsh-sam-build"
if (Test-Path $buildDir) { Remove-Item -Recurse -Force $buildDir }

sam build -t (Join-Path $root "infra\template.yaml") --build-dir $buildDir
if ($LASTEXITCODE -ne 0) { throw "sam build failed" }
sam deploy --template-file (Join-Path $buildDir "template.yaml") --stack-name winter-shift-handover `
    --region ap-south-1 --resolve-s3 --capabilities CAPABILITY_IAM `
    --no-confirm-changeset --no-fail-on-empty-changeset `
    --parameter-overrides BackupAiModel=default AllowedOrigin=https://main.d1tuesire5nrii.amplifyapp.com  # SAM otherwise keeps a parameter's previous value
if ($LASTEXITCODE -ne 0) { throw "sam deploy failed" }
