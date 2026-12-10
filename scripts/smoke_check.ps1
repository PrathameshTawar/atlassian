param(
    [string]$BaseUrl = "",
    [switch]$RunTests,
    [int]$MaxLatencyMs = 2000
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$BackendDir = Join-Path $RepoRoot "backend"
$ServerProc = $null
$TempDb = $null

function Assert-EndpointSmoke {
    param([string]$TargetBaseUrl, [int]$LatencyBudgetMs)

    $trimmed = $TargetBaseUrl.TrimEnd("/")

    # (a) /health returns HTTP 200 within latency budget
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $healthResp = Invoke-WebRequest -Uri "$trimmed/health" -Method GET -UseBasicParsing -TimeoutSec 10
    $sw.Stop()

    if ($healthResp.StatusCode -ne 200) {
        throw "Expected /health 200, got $($healthResp.StatusCode)"
    }
    if ($sw.ElapsedMilliseconds -gt $LatencyBudgetMs) {
        throw "/health exceeded ${LatencyBudgetMs}ms budget (took $($sw.ElapsedMilliseconds)ms)"
    }
    Write-Host "[PASS] GET /health -> 200 in $($sw.ElapsedMilliseconds)ms"

    # (a2) /healthz readiness check returns HTTP 204
    $hzResp = Invoke-WebRequest -Uri "$trimmed/healthz" -Method GET -UseBasicParsing -TimeoutSec 10
    if ($hzResp.StatusCode -ne 204) {
        throw "Expected /healthz 204, got $($hzResp.StatusCode)"
    }
    Write-Host "[PASS] GET /healthz -> 204 No Content"

    # (b) Unsigned A2A request must return HTTP 401 (proving FIT enforcement is active)
    $a2aBody = '{"jsonrpc":"2.0","id":1,"method":"message/send","params":{"message":{"parts":[{"text":"REL-101"}]}}}'
    $unauthCode = 0
    try {
        $resp = Invoke-WebRequest -Uri "$trimmed/a2a/json-rpc" -Method POST -ContentType "application/json" -Body $a2aBody -UseBasicParsing -TimeoutSec 10
        $unauthCode = [int]$resp.StatusCode
    }
    catch {
        if ($_.Exception.Response) {
            $unauthCode = [int]$_.Exception.Response.StatusCode.value__
        }
        else {
            throw
        }
    }

    if ($unauthCode -ne 401) {
        throw "Expected unsigned POST /a2a/json-rpc to return 401, got $unauthCode"
    }
    Write-Host "[PASS] Unsigned POST /a2a/json-rpc -> 401 Unauthorized (FIT auth active)"
}

try {
    if ($RunTests) {
        Write-Host "Running Release Gate pytest suite..."
        Push-Location $BackendDir
        try {
            python -m pytest -v
            if ($LASTEXITCODE -ne 0) { throw "pytest failed with exit code $LASTEXITCODE" }
        }
        finally {
            Pop-Location
        }
    }

    if (-not $BaseUrl) {
        $port = 18080
        $BaseUrl = "http://127.0.0.1:$port"
        $TempDb = Join-Path ([System.IO.Path]::GetTempPath()) ("release_gate_smoke_" + [guid]::NewGuid().ToString("N") + ".db")
        $env:SQLITE_DB_PATH = $TempDb
        $env:APP_ENV = "local"
        $env:PROVIDER_MODE = "fixture"
        $env:LLM_MODE = "mock"

        Write-Host "Starting temporary local uvicorn server on $BaseUrl ..."
        $ServerProc = Start-Process -FilePath "python" -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$port") -WorkingDirectory $BackendDir -PassThru -WindowStyle Hidden

        $ready = $false
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Milliseconds 300
            try {
                $ping = Invoke-WebRequest -Uri "$BaseUrl/health" -Method GET -UseBasicParsing -TimeoutSec 2
                if ($ping.StatusCode -eq 200) {
                    $ready = $true
                    break
                }
            }
            catch { }
        }
        if (-not $ready) {
            throw "Temporary local uvicorn server failed to become ready on $BaseUrl"
        }
    }

    Assert-EndpointSmoke -TargetBaseUrl $BaseUrl -LatencyBudgetMs $MaxLatencyMs
}
finally {
    if ($ServerProc -and -not $ServerProc.HasExited) {
        Stop-Process -Id $ServerProc.Id -Force -ErrorAction SilentlyContinue
    }
    if ($TempDb -and (Test-Path $TempDb)) {
        Remove-Item -Force -ErrorAction SilentlyContinue $TempDb
    }
}
