# Local development services. Usage: .\scripts\dev.ps1 up | migrate | check | down | keepalive | obs-up | obs-down
param([Parameter(Mandatory)][ValidateSet('up', 'migrate', 'check', 'down', 'keepalive', 'obs-up', 'obs-down')][string]$Command)

$distro = 'Ubuntu-24.04'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$compose = @('-d', $distro, '--cd', $root, '--', 'docker', 'compose', '--env-file', '.env', '-f', 'infra/compose.dev.yml')
$stack = $compose + @('-f', 'infra/compose.obs.yml')  # the monitoring drill

switch ($Command) {
    'up' {
        uv run python scripts/gen_env.py
        # WSL stops an idle distro even with containers running; one hidden process keeps it alive.
        Start-Process wsl.exe -ArgumentList '-d', $distro, '--', 'sleep', 'infinity' -WindowStyle Hidden
        wsl.exe @compose up -d --wait
        if ($LASTEXITCODE -eq 0) { wsl.exe @compose exec -T postgres bash /docker-entrypoint-initdb.d/01-test-db.sh }
    }
    'obs-up' {
        uv run python scripts/gen_env.py --add-missing
        uv run python -m scripts.obs render
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        Start-Process wsl.exe -ArgumentList '-d', $distro, '--', 'sleep', 'infinity' -WindowStyle Hidden
        $env:WSLENV = "FAULT_PROVIDER:$env:WSLENV"  # so that a drill's value reaches compose
        wsl.exe @stack up -d --build --wait
    }
    # only what obs-up added: the development services stay up
    'obs-down' { wsl.exe @stack rm --stop --force api worker prometheus alertmanager grafana postgres-exporter redis-exporter node-exporter }
    'migrate' { uv run alembic upgrade head }
    'check' { uv run python scripts/check_env.py }
    'down' {
        wsl.exe @compose down --remove-orphans  # the drill's containers too, if obs-down was not run
        # Terminating WSL would take the production stack with it, so only do it when that is known not to run.
        $production = wsl.exe -d $distro -- docker ps -q --filter 'label=com.docker.compose.project=anveshak'
        if ($LASTEXITCODE -ne 0) { Write-Host 'Could not ask Docker what is running. WSL is left on.' }
        elseif ($production) { Write-Host 'Production containers are running. WSL is left on.' }
        else { wsl.exe --terminate $distro }
    }
    'keepalive' {
        # WSL stops an idle distro, containers and timers with it. This task holds it open from sign-in on.
        # Undo: Unregister-ScheduledTask -TaskName 'Anveshak WSL keepalive'
        $task = @{
            TaskName = 'Anveshak WSL keepalive'
            Action   = New-ScheduledTaskAction -Execute 'conhost.exe' -Argument "--headless wsl.exe -d $distro -- sleep infinity"
            Trigger  = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
            Settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
        }
        Register-ScheduledTask @task -Force
    }
}
exit $LASTEXITCODE
