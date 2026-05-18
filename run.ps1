param(
    [Parameter(Position=0)]
    [string]$Mode = 'schedule'
)

# once или schedule

$ErrorActionPreference = "Stop"

# UTF-8
chcp 65001 > $null
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUNBUFFERED = "1"

# Venv
if (-not (Test-Path ".venv")) { python -m venv .venv }
$python = ".venv\Scripts\python.exe"

# Зависимости
& $python -m pip install --upgrade pip -q
& $python -m pip install -r requirements.txt -q

# БД по умолчанию
if (-not $env:DATABASE_URL) {
    $env:DATABASE_URL = "postgresql+psycopg://postgres:postgres@localhost:5432/articles"
}

# Запуск PostgreSQL
docker-compose up -d db

# Ожидание готовности (простое)
Write-Host "Ожидание PostgreSQL..." -ForegroundColor Yellow
$attempt = 0
while ($attempt -lt 30) {
    $attempt++
    $result = docker-compose exec -T db pg_isready -U postgres 2>&1
    if ($LASTEXITCODE -eq 0) {
        Write-Host "PostgreSQL готов!" -ForegroundColor Green
        break
    }
    Start-Sleep -Seconds 2
}

Start-Sleep -Seconds 2

Get-ChildItem -Recurse -Filter "*.pyc" | Remove-Item
Get-ChildItem -Recurse -Filter "__pycache__" -Directory | Remove-Item -Recurse

# Запуск пайплайна
Write-Host "`nЗапуск режим: $Mode`n" -ForegroundColor Cyan
& $python -u -m pipeline --mode $Mode

exit $LASTEXITCODE
