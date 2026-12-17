# Local development services. Usage: .\scripts\dev.ps1 up | migrate | check | down
param([Parameter(Mandatory)][ValidateSet('up', 'migrate', 'check', 'down')][string]$Command)

$distro = 'Ubuntu-24.04'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$compose = @('-d', $distro, '--cd', $root, '--', 'docker', 'compose', '--env-file', '.env', '-f', 'infra/compose.dev.yml')

switch ($Command) {
    'up' {
        uv run python scripts/gen_env.py
        # WSL stops an idle distro even with containers running; one hidden process keeps it alive.
        Start-Process wsl.exe -ArgumentList '-d', $distro, '--', 'sleep', 'infinity' -WindowStyle Hidden
        wsl.exe @compose up -d --wait
        if ($LASTEXITCODE -eq 0) { wsl.exe @compose exec -T postgres bash /docker-entrypoint-initdb.d/01-test-db.sh }
    }
    'migrate' { uv run alembic upgrade head }
    'check' { uv run python scripts/check_env.py }
    'down' {
        wsl.exe @compose down
        wsl.exe --terminate $distro
    }
}
exit $LASTEXITCODE
