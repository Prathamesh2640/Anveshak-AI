# Local development services. Usage: .\scripts\dev.ps1 up | check | down
param([Parameter(Mandatory)][ValidateSet('up', 'check', 'down')][string]$Command)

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
    }
    'check' { uv run python scripts/check_env.py }
    'down' {
        wsl.exe @compose down
        wsl.exe --terminate $distro
    }
}
exit $LASTEXITCODE
