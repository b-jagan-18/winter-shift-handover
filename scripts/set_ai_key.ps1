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

# Check the key works before saving it (lists the models it can use).
try {
    $models = Invoke-RestMethod -Uri "https://generativelanguage.googleapis.com/v1beta/openai/models" -Headers @{ Authorization = "Bearer $key" }
    $flash = $models.data.id | Where-Object { $_ -match "flash" -and $_ -notmatch "image|tts|audio|live|embedding" }
    Write-Host "Key works. Flash models available: $(($flash | Select-Object -First 6) -join ', ')" -ForegroundColor Green
} catch {
    Write-Host "Google rejected this key: $($_.Exception.Message). Nothing was saved." -ForegroundColor Red; exit 1
}

aws ssm put-parameter --region $Region --name $Name --type SecureString --value $key --overwrite --output text | Out-Null
if ($LASTEXITCODE -ne 0) { Write-Host "Saving to AWS failed (are you signed in? run: aws login)" -ForegroundColor Red; exit 1 }
$key = $null
Write-Host "Saved, encrypted, as $Name in $Region. The app will use it within a minute." -ForegroundColor Green
