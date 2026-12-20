# Put Anveshak on the public internet from this laptop. Run it yourself, in your own terminal.
#   .\scripts\live.ps1 go       first time: set up WSL, open Funnel, publish, deploy, fill the index
#   .\scripts\live.ps1 status   what is running, and whether the public address answers
#   .\scripts\live.ps1 off      close the public address and stop the containers
#   .\scripts\live.ps1 on       start them again and reopen it
# Root steps run as `wsl -u root`: you own the machine, so no sudo password is asked for.
param([Parameter(Mandatory)][ValidateSet('go', 'on', 'off', 'status')][string]$Command)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$site = 'https://anveshak-ai.pages.dev'
$port = 27831  # Caddy's published port; not one that other programs take by default, Funnel forwards to its holder
$repo = 'Prathamesh2640/Anveshak-AI'
$package = 'https://github.com/users/Prathamesh2640/packages/container/anveshak/settings'

function Invoke-Root { wsl.exe -d Ubuntu-24.04 -u root --cd $root --exec @args }
function Assert-Ok($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" } }

function Show-Site {
    try {
        $health = Invoke-RestMethod "$site/healthz" -TimeoutSec 30
        Write-Host "$site answers, release $($health.release)"
    } catch {
        Write-Host "$site does not answer yet: $($_.Exception.Message)"
    }
}

function Enable-Backups {
    Invoke-Root test -f /etc/anveshak/rclone.conf
    if ($LASTEXITCODE -eq 0) {
        Invoke-Root systemctl enable --now anveshak-backup.timer
        Assert-Ok 'enabling the backup timer'
        Write-Host 'Backups: every night, encrypted, to Google Drive.'
        return
    }
    Write-Warning @"
BACKUPS ARE OFF: history, feedback and takedowns exist only on this laptop. To turn them on:
  wsl -d Ubuntu-24.04 -u root -- rclone config --config /etc/anveshak/rclone.conf    (new remote, name it gdrive)
  .\scripts\live.ps1 on
"@
}

function Publish-App {
    $last = gh run list --repo $repo --workflow ci.yml --branch main --event push --limit 1 --json 'databaseId,status' |
        Out-String | ConvertFrom-Json
    Assert-Ok 'listing the CI runs'
    $id = $last[0].databaseId
    if ($last[0].status -ne 'completed') {
        gh run watch $id --repo $repo --exit-status
        Assert-Ok "CI run $id"
    }
    gh run rerun $id --repo $repo
    Assert-Ok 'starting the publish run'
    Write-Host 'Waiting for CI to test, build and push the image (about 10 minutes)...'
    $deadline = (Get-Date).AddMinutes(30)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 20
        $jobs = (gh run view $id --repo $repo --json jobs | Out-String | ConvertFrom-Json).jobs
        # 'skipped' is what the run said before GO_LIVE was set
        $done = @($jobs | Where-Object { $_.name -in 'publish', 'pages' -and $_.conclusion -and $_.conclusion -ne 'skipped' })
        if ($done | Where-Object { $_.conclusion -ne 'success' }) { throw "see: gh run view $id --log-failed" }
        if ($done.Count -eq 2) { return }
    }
    throw "CI run $id did not publish in 30 minutes"
}

function Start-FirstDeploy {
    while ($true) {
        # deploy.py marks an image that failed its migration or smoke test, and does not try it again on its own
        Invoke-Root rm -f /srv/anveshak/state/failed
        Invoke-Root systemctl start anveshak-deploy.service
        Invoke-Root test -f /srv/anveshak/state/last_good
        if ($LASTEXITCODE -eq 0) { return }
        Invoke-Root journalctl -u anveshak-deploy -n 6 --no-pager -o cat
        Write-Host "The lines above say why. If the registry refused the image: open $package, Change visibility, Public."
        Read-Host 'Press Enter to try again, or Ctrl+C to stop'
    }
}

switch ($Command) {
    'go' {
        gh auth status | Out-Null
        Assert-Ok 'gh auth status (run: gh auth login)'
        tailscale status | Out-Null
        Assert-Ok 'tailscale status (sign in to Tailscale)'
        & "$PSScriptRoot\dev.ps1" up  # the index is copied from the development database
        Assert-Ok 'starting the development containers'

        Write-Host "`n== Set up WSL. If asked for the age public key, paste BACKUP_AGE_PUBLIC_KEY from .env"
        Invoke-Root bash infra/host/setup.sh
        Assert-Ok 'infra/host/setup.sh'

        Write-Host "`n== Open Funnel. If it prints a link, open it, allow Funnel, then run this again"
        tailscale funnel --bg $port
        Assert-Ok 'tailscale funnel'
        $name = (tailscale status --json | Out-String | ConvertFrom-Json).Self.DNSName.TrimEnd('.')

        Write-Host "`n== Give GitHub the origin address and its secret (never shown)"
        $secret = (Invoke-Root sed -n 's/^ORIGIN_AUTH_SECRET=//p' /etc/anveshak/caddy.env | Out-String).Trim()
        if (-not $secret) { throw 'no ORIGIN_AUTH_SECRET in /etc/anveshak/caddy.env' }
        $secret | gh secret set ORIGIN_AUTH_SECRET --repo $repo
        Assert-Ok 'gh secret set ORIGIN_AUTH_SECRET'
        $secret = $null
        gh secret set ORIGIN_URL --repo $repo --body "https://$name"
        Assert-Ok 'gh secret set ORIGIN_URL'
        gh variable set PUBLIC_URL --repo $repo --body $site
        Assert-Ok 'gh variable set PUBLIC_URL'
        gh variable set GO_LIVE --repo $repo --body true
        Assert-Ok 'gh variable set GO_LIVE'

        Write-Host "`n== Publish"
        Publish-App
        Invoke-Root systemctl enable --now anveshak-deploy.timer
        Assert-Ok 'enabling the deploy timer'
        Write-Host "`n== First deploy"
        Start-FirstDeploy
        Write-Host "`n== Fill the index"
        Invoke-Root bash infra/host/seed.sh
        Assert-Ok 'infra/host/seed.sh'
        Enable-Backups
        Show-Site
        Write-Host "`nLast step, in the Cloudflare dashboard: add anveshak-ai.pages.dev to your Turnstile widget's hostnames."
    }
    'on' {
        Invoke-Root bash infra/host/switch.sh on
        Assert-Ok 'starting the containers'
        tailscale funnel --bg $port
        Assert-Ok 'tailscale funnel'
        Enable-Backups
        Show-Site
    }
    'off' {
        tailscale funnel --https=443 off
        Invoke-Root bash infra/host/switch.sh off
        Assert-Ok 'stopping the containers'
        if ((tailscale funnel status | Out-String) -match ":$port\b") {
            throw 'the containers are stopped but Funnel still forwards to this laptop: run  tailscale funnel reset'
        }
        Write-Host "Off. $site still loads and says the app is offline."
    }
    'status' {
        wsl.exe -d Ubuntu-24.04 --cd $root --exec bash infra/host/switch.sh status
        tailscale funnel status
        Show-Site
    }
}
