<#
.SYNOPSIS
  Запуск KepilDik одной командой на Windows.
.DESCRIPTION
  1. Находит Python 3.12 и создаёт окружение .venv (только при первом запуске).
  2. Ставит зависимости, если requirements.txt изменился.
  3. Поднимает личный кластер PostgreSQL (tools/local_postgres.py).
  4. Сообщает, доступна ли локальная модель Ollama qwen2.5:7b.
  5. Запускает сервер и открывает браузер.
.EXAMPLE
  .\start.ps1                 # обычный запуск на http://127.0.0.1:8765/
  .\start.ps1 -Port 8800      # другой порт
  .\start.ps1 -NoBrowser      # не открывать браузер
  .\start.ps1 -Test           # прогнать автотесты вместо запуска сервера
#>
param(
    [int]$Port = 8765,
    [switch]$NoBrowser,
    [switch]$Test
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'
$Root = $PSScriptRoot
Set-Location $Root

function Write-Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }
function Stop-WithError($text) { Write-Host "`nОшибка: $text" -ForegroundColor Red; exit 1 }

# 1. Python 3.12 и виртуальное окружение
$VenvPython = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $VenvPython)) {
    Write-Step 'Создаю окружение Python (.venv)'
    $created = $false
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3.12 -m venv .venv 2>$null
        $created = ($LASTEXITCODE -eq 0)
    }
    if (-not $created -and (Get-Command python -ErrorAction SilentlyContinue)) {
        $version = & python -c "import sys; print('%d.%d' % sys.version_info[:2])"
        if ($version -ne '3.12') { Stop-WithError "нужен Python 3.12, найден $version. Установите его с https://www.python.org/downloads/" }
        & python -m venv .venv
        $created = ($LASTEXITCODE -eq 0)
    }
    if (-not $created) { Stop-WithError 'Python 3.12 не найден. Установите его с https://www.python.org/downloads/' }
}

# 2. Зависимости (повторно только при изменении файлов требований)
$requirements = @('requirements.txt')
if ($Test) { $requirements += 'app\acceptance\requirements.txt' }
$hash = ($requirements | ForEach-Object { (Get-FileHash $_ -Algorithm SHA256).Hash }) -join ''
$marker = Join-Path $Root '.venv\.requirements.sha256'
if (-not (Test-Path $marker) -or (Get-Content $marker -Raw).Trim() -ne $hash) {
    Write-Step 'Устанавливаю зависимости'
    foreach ($file in $requirements) {
        & $VenvPython -m pip install --disable-pip-version-check -q -r $file
        if ($LASTEXITCODE -ne 0) { Stop-WithError "не удалось установить зависимости из $file" }
    }
    if ($Test) {
        & $VenvPython -m playwright install chromium --only-shell
        if ($LASTEXITCODE -ne 0) { Stop-WithError 'не удалось установить Chromium для приёмочных тестов' }
    }
    Set-Content $marker $hash
}

# 3. PostgreSQL
if ($env:DATABASE_URL) {
    Write-Step 'Использую базу из переменной DATABASE_URL'
} else {
    Write-Step 'Запускаю PostgreSQL'
    & $VenvPython tools\local_postgres.py
    if ($LASTEXITCODE -ne 0) {
        Stop-WithError 'PostgreSQL не запустился. Установите PostgreSQL 18 (https://www.postgresql.org/download/windows/) или задайте DATABASE_URL.'
    }
}

# 4. Локальный ИИ (необязательно)
Write-Step 'Проверяю локальный ИИ'
try {
    $tags = Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 2
    if ($tags.models.name -contains 'qwen2.5:7b') {
        Write-Host 'Ollama и qwen2.5:7b найдены: помощник отвечает с ИИ.' -ForegroundColor Green
    } else {
        Write-Host 'Ollama запущена, но модели нет. Выполните: ollama pull qwen2.5:7b' -ForegroundColor Yellow
    }
} catch {
    Write-Host 'Ollama не найдена: помощник будет давать подсказки по правилам. Для ИИ установите Ollama и выполните: ollama pull qwen2.5:7b' -ForegroundColor Yellow
}

# Режим автотестов
if ($Test) {
    Write-Step 'Приёмочные сценарии (tools/check_demo.py)'
    & $VenvPython tools\check_demo.py
    $acceptance = $LASTEXITCODE
    Write-Step 'Серверные тесты (app/tests)'
    & $VenvPython -m unittest discover -s app\tests
    $unit = $LASTEXITCODE
    if ($acceptance -ne 0 -or $unit -ne 0) { Stop-WithError 'есть упавшие тесты, подробности выше' }
    Write-Host "`nВсе тесты прошли." -ForegroundColor Green
    exit 0
}

# 5. Сервер
$Url = "http://127.0.0.1:$Port/"
if (-not $NoBrowser) {
    # Браузер открывается, как только сервер начнёт отвечать.
    Start-Job -ArgumentList $Url -ScriptBlock {
        param($u)
        for ($i = 0; $i -lt 60; $i++) {
            try { Invoke-WebRequest $u -UseBasicParsing -TimeoutSec 1 | Out-Null; Start-Process $u; return }
            catch { Start-Sleep -Milliseconds 500 }
        }
    } | Out-Null
}
Write-Step "Запускаю KepilDik на $Url"
Write-Host 'Остановить сервер: Ctrl+C' -ForegroundColor DarkGray
& $VenvPython app\server.py --port $Port
