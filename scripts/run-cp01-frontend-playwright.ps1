$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $repo 'backend'
$frontend = Join-Path $repo 'frontend'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$out = Join-Path $repo "output\cp01\playwright-$stamp"
New-Item -ItemType Directory -Force -Path $out | Out-Null

$env:MONGODB_URI = $env:MONGODB_TEST_URI
$env:MONGODB_DATABASE = 'teleconsult_test'
$env:MONGODB_ENABLED = 'true'
$env:MONGODB_REPOSITORIES_ENABLED = 'true'
$python = Join-Path $backend '.venv\Scripts\python.exe'
$db = & $python -c "from teleconsult.config.settings import get_settings; print(get_settings().mongodb_database)"
if ($db.Trim() -ne 'teleconsult_test') { throw "Refusing to run: database is '$db', expected teleconsult_test" }

$backendOut = Join-Path $out 'backend.log'
$backendErr = Join-Path $out 'backend.err.log'
$frontendOut = Join-Path $out 'frontend.log'
$frontendErr = Join-Path $out 'frontend.err.log'
$bp = Start-Process $python -ArgumentList '-m','uvicorn','teleconsult.main:app','--host','127.0.0.1','--port','8011' -WorkingDirectory $backend -RedirectStandardOutput $backendOut -RedirectStandardError $backendErr -WindowStyle Hidden -PassThru
$fp = Start-Process 'npm.cmd' -ArgumentList 'run','dev','--','--host','127.0.0.1','--port','4174' -WorkingDirectory $frontend -RedirectStandardOutput $frontendOut -RedirectStandardError $frontendErr -WindowStyle Hidden -PassThru
Set-Content (Join-Path $out 'processes.txt') "backend_pid=$($bp.Id)`nfrontend_pid=$($fp.Id)"

try {
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        try { & curl.exe -fsS --max-time 2 http://127.0.0.1:8011/health | Out-File (Join-Path $out 'backend-health.json'); $ready = $true; break } catch { Start-Sleep 2 }
    }
    if (-not $ready) { throw 'Backend health check failed on 127.0.0.1:8011' }
    & curl.exe -fsS --max-time 5 http://127.0.0.1:4174/ | Out-File (Join-Path $out 'frontend-health.html')
    $env:PLAYWRIGHT_BASE_URL = 'http://127.0.0.1:4174'
    $env:PLAYWRIGHT_SKIP_WEBSERVER = '1'
    $env:E2E_API_BASE_URL = 'http://127.0.0.1:8011'
    Push-Location $frontend
    npm run lint 2>&1 | Tee-Object (Join-Path $out 'eslint.log')
    Set-Content (Join-Path $out 'eslint.exitcode') $LASTEXITCODE
    npm run build 2>&1 | Tee-Object (Join-Path $out 'build.log')
    Set-Content (Join-Path $out 'build.exitcode') $LASTEXITCODE
    $env:PLAYWRIGHT_JUNIT_OUTPUT_FILE = (Join-Path $out 'playwright.junit.xml')
    npx playwright test --reporter=list,junit 2>&1 | Tee-Object (Join-Path $out 'playwright.log')
    $code = $LASTEXITCODE
    Set-Content (Join-Path $out 'playwright.exitcode') $code
    Pop-Location
    if ($code -ne 0) { exit $code }
} finally {
    if ($bp -and -not $bp.HasExited) { Stop-Process -Id $bp.Id -Force }
    if ($fp -and -not $fp.HasExited) { Stop-Process -Id $fp.Id -Force }
}
