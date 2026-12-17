[CmdletBinding()]
param(
    [switch]$Dev,
    [switch]$Tunnel,
    [switch]$Minio,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $ScriptDir
Set-Location $RootDir

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Error "Docker is required. Install Docker Desktop and try again."
    exit 1
}

docker compose version *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Error "Docker Compose v2 is required ('docker compose')."
    exit 1
}

function New-RandomHex([int]$ByteLength) {
    $bytes = New-Object byte[] $ByteLength
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
    }
    finally {
        $rng.Dispose()
    }
    return ([System.BitConverter]::ToString($bytes) -replace "-", "").ToLowerInvariant()
}

function New-FernetKey {
    $bytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
    }
    finally {
        $rng.Dispose()
    }
    $b64 = [System.Convert]::ToBase64String($bytes)
    return $b64.Replace("+", "-").Replace("/", "_")
}

$EnvFile = Join-Path $RootDir ".env"
$EnvExampleFile = Join-Path $RootDir ".env.example"

if (-not (Test-Path $EnvFile)) {
    if (-not (Test-Path $EnvExampleFile)) {
        Write-Error "Missing .env.example in $RootDir"
        exit 1
    }

    $content = Get-Content -Path $EnvExampleFile -Raw -Encoding UTF8
    $dbPass = New-RandomHex -ByteLength 16
    $fernetKey = New-FernetKey

    $content = $content -replace "POSTGRES_PASSWORD=change_me_postgres_password", "POSTGRES_PASSWORD=$dbPass"
    $content = $content -replace "DATABASE_URL=postgresql://postqueue:change_me_postgres_password@postgres:5432/postqueue", "DATABASE_URL=postgresql://postqueue:$dbPass@postgres:5432/postqueue"
    $content = $content -replace "TOKEN_ENCRYPTION_KEY=change_me_generate_fernet_key", "TOKEN_ENCRYPTION_KEY=$fernetKey"

    if (-not $Dev) {
        $content = $content -replace "(?m)^STORAGE_BACKEND=s3\r?$", "STORAGE_BACKEND=local"
    }

    [System.IO.File]::WriteAllText($EnvFile, $content, [System.Text.UTF8Encoding]::new($false))
    Write-Host "Created .env from .env.example with generated local credentials."
}

$ComposeFile = if ($Dev -or -not (Test-Path (Join-Path $RootDir "docker-compose.release.yml"))) {
    "docker-compose.yml"
}
else {
    "docker-compose.release.yml"
}

$ComposeArgs = @("compose", "-f", $ComposeFile)
if ($Minio) {
    $ComposeArgs += @("--profile", "minio")
}
if ($Tunnel) {
    $ComposeArgs += @("--profile", "tunnel")
}
$ComposeArgs += @("up", "-d")
if ($Dev) {
    $ComposeArgs += "--build"
}

Write-Host "Starting Postqueue via $ComposeFile..."
& docker @ComposeArgs
if ($LASTEXITCODE -ne 0) {
    Write-Error "Failed to start Postqueue containers."
    exit $LASTEXITCODE
}

$HealthUrl = "http://localhost:8000/health"
$Ready = $false
for ($i = 0; $i -lt 30; $i++) {
    try {
        $resp = Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 2
        if ($resp.StatusCode -eq 200) {
            $Ready = $true
            break
        }
    }
    catch {
        Start-Sleep -Seconds 1
    }
}

Write-Host "Postqueue is available at http://localhost:8000"
if ($Tunnel) {
    Write-Host "Check Cloudflare Tunnel URL with: docker compose -f $ComposeFile logs cloudflared"
}
if (-not $Ready) {
    Write-Warning "API health endpoint did not respond within 30s. Check logs with: docker compose -f $ComposeFile logs api"
}
elseif (-not $NoBrowser) {
    Start-Process "http://localhost:8000"
}
