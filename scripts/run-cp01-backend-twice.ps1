$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $repo 'backend'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$out = Join-Path $repo "output\cp01\backend-$stamp"
New-Item -ItemType Directory -Force -Path $out | Out-Null

$env:MONGODB_URI = $env:MONGODB_TEST_URI
$env:MONGODB_DATABASE = 'teleconsult_test'
$env:MONGODB_ENABLED = 'true'
$env:MONGODB_REPOSITORIES_ENABLED = 'true'

$python = Join-Path $backend '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw "Backend virtualenv not found: $python" }
$db = & $python -c "from teleconsult.config.settings import get_settings; print(get_settings().mongodb_database)"
if ($db.Trim() -ne 'teleconsult_test') { throw "Refusing to run: database is '$db', expected teleconsult_test" }
Set-Content (Join-Path $out 'database.txt') "verified_database=teleconsult_test"

$results = @()
for ($run = 1; $run -le 2; $run++) {
    $log = Join-Path $out "run-$run.log"
    $junit = Join-Path $out "run-$run.junit.xml"
    $stdout = Join-Path $out "run-$run.stdout.log"
    $stderr = Join-Path $out "run-$run.stderr.log"
    $proc = Start-Process -FilePath $python -ArgumentList @('-m', 'pytest', '-q', "--junitxml=$junit") `
        -WorkingDirectory $backend -RedirectStandardOutput $stdout -RedirectStandardError $stderr `
        -WindowStyle Hidden -PassThru
    $proc.WaitForExit()
    $code = $proc.ExitCode
    Get-Content $stdout, $stderr -ErrorAction SilentlyContinue | Tee-Object -FilePath $log
    Set-Content (Join-Path $out "run-$run.exitcode") $code
    $results += [pscustomobject]@{ Run = $run; ExitCode = $code; Log = $log; JUnit = $junit }
    if ($code -ne 0) { break }
}
$results | Export-Csv (Join-Path $out 'summary.csv') -NoTypeInformation
$results | Format-Table -AutoSize
if (($results | Where-Object ExitCode -ne 0).Count -gt 0 -or $results.Count -ne 2) { exit 1 }
