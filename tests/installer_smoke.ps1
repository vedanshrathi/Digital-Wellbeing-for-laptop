$ErrorActionPreference = 'Stop'
$installer = (Resolve-Path $args[0]).Path
$root = Join-Path ([System.IO.Path]::GetTempPath()) ('wellbeing-install-smoke-' + [guid]::NewGuid().ToString('N'))
$installDir = Join-Path $root 'install'
$runtimeDir = Join-Path $root 'runtime'
$dbPath = Join-Path $runtimeDir 'smoke.db'
$env:WELLBEING_RUNTIME_DIR = $runtimeDir
$env:WELLBEING_DB_PATH = $dbPath
$portListener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
$portListener.Start()
$port = ([System.Net.IPEndPoint]$portListener.LocalEndpoint).Port
$portListener.Stop()
$env:WELLBEING_PORT = [string]$port
$exe = Join-Path $installDir 'DigitalWellbeing.exe'
$installed = $false
try {
    & $installer /VERYSILENT /SUPPRESSMSGBOXES /NORESTART "/DIR=$installDir"
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $exe)) { throw 'Per-user installer did not install the executable.' }
    $installed = $true
    & $exe start
    if ($LASTEXITCODE -ne 0) { throw 'Installed executable did not start.' }
    $deadline = (Get-Date).AddSeconds(45)
    $healthy = $false
    while ((Get-Date) -lt $deadline) {
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/health" -TimeoutSec 3
            if ($health.tracker -eq 'running') { $healthy = $true; break }
        } catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $healthy) { throw 'Installed app did not become healthy.' }
    & $exe stop
    if ($LASTEXITCODE -ne 0) { throw 'Installed executable did not stop cleanly.' }
    if (-not (Test-Path -LiteralPath $dbPath)) { throw 'Installed app did not use its isolated database.' }
    $uninstaller = Join-Path $installDir 'unins000.exe'
    & $uninstaller /VERYSILENT /SUPPRESSMSGBOXES /NORESTART
    if ($LASTEXITCODE -ne 0 -or (Test-Path -LiteralPath $exe)) { throw 'Per-user uninstaller did not remove app files.' }
    if (-not (Test-Path -LiteralPath $dbPath)) { throw 'Uninstall unexpectedly removed user data.' }
    Write-Output 'Per-user install, startup, service shutdown, uninstall, and data retention passed.'
} finally {
    if ($installed -and (Test-Path -LiteralPath $exe)) {
        try { & $exe stop } catch { }
    }
    Remove-Item Env:WELLBEING_RUNTIME_DIR -ErrorAction SilentlyContinue
    Remove-Item Env:WELLBEING_DB_PATH -ErrorAction SilentlyContinue
    Remove-Item Env:WELLBEING_PORT -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue
}
