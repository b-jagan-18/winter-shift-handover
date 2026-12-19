# Store the backup AI model's API key (Google Gemini by default) encrypted in AWS SSM Parameter Store.
# The key is typed into a hidden prompt: it never appears on screen, in chat, in the repo or in shell history.
#   .\scripts\set_ai_key.ps1
param(
    [string]$Name = "/winter-shift-handover/backup-ai-key",
    [string]$Region = "ap-south-1"
)
$ErrorActionPreference = "Stop"
$secure = Read-Host "Paste your API key (it stays hidden), then press Enter" -AsSecureString
$key = [System.Net.NetworkCredential]::new("", $secure).Password.Trim()
if ($key.Length -lt 20) { Write-Host "That doesn't look like an API key. Nothing was saved." -ForegroundColor Red; exit 1 }

# Check the key really works with the models the app uses (wsh/llm.py DEFAULT_BACKUP_MODELS) before saving.
# Google's model list also shows models that new keys can't call, so this sends a tiny real request instead.
$ok = $null
foreach ($model in @("gemini-3.5-flash-lite", "gemini-3.1-flash-lite-preview", "gemini-flash-lite-latest")) {
    try {
        $body = @{ model = $model; max_tokens = 5; messages = @(@{ role = "user"; content = "Say OK" }) } | ConvertTo-Json -Depth 4
        Invoke-RestMethod -Method Post -Uri "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions" `
            -Headers @{ Authorization = "Bearer $key" } -ContentType "application/json" -Body $body -TimeoutSec 30 | Out-Null
        $ok = $model; break
    } catch {
        Write-Host "  $model didn't answer: $($_.Exception.Message)" -ForegroundColor Yellow
    }
}
if (-not $ok) { Write-Host "This key couldn't use the app's Gemini models. Nothing was saved." -ForegroundColor Red; exit 1 }
Write-Host "Key works with $ok." -ForegroundColor Green

aws ssm put-parameter --region $Region --name $Name --type SecureString --value $key --overwrite --output text | Out-Null
if ($LASTEXITCODE -ne 0) { Write-Host "Saving to AWS failed (are you signed in? run: aws login)" -ForegroundColor Red; exit 1 }
$key = $null
Write-Host "Saved, encrypted, as $Name in $Region. The app will use it within a minute." -ForegroundColor Green
