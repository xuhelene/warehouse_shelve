param([string]$Docker = "docker", [string]$OutputDirectory = "dist/docker-linux-amd64", [string]$Dockerfile = "Dockerfile")
$ErrorActionPreference = "Stop"
if (Test-Path -LiteralPath $Docker -PathType Leaf) {
    $env:PATH = (Split-Path -Parent (Resolve-Path $Docker)) + [IO.Path]::PathSeparator + $env:PATH
}
Set-Location (Split-Path -Parent $PSScriptRoot)
$Delivery = Join-Path (Get-Location) $OutputDirectory
New-Item -ItemType Directory -Force $Delivery | Out-Null
& $Docker build --platform linux/amd64 -f $Dockerfile -t warehouse-shelve:linux-amd64 .
if ($LASTEXITCODE -ne 0) { throw "Docker build failed" }
& $Docker image inspect warehouse-shelve:linux-amd64 --format '{{.Os}}/{{.Architecture}}'
if ($LASTEXITCODE -ne 0) { throw "Image inspection failed" }
$TestRoot = Join-Path (Get-Location) (".tmp/docker-test-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force "$TestRoot/results", "$TestRoot/config" | Out-Null
$Name = "warehouse-test-" + [guid]::NewGuid().ToString('N')
try {
    & $Docker run -d --name $Name --mount "type=bind,source=$TestRoot/results,target=/app/results" --mount "type=bind,source=$TestRoot/config,target=/app/config" warehouse-shelve:linux-amd64
    if ($LASTEXITCODE -ne 0) { throw "Test container failed to start" }
    for ($i = 0; $i -lt 60; $i++) {
        $Health = & $Docker inspect --format '{{.State.Health.Status}}' $Name
        if ($LASTEXITCODE -ne 0) { throw "Health inspection failed" }
        if ($Health -eq 'healthy') { break }
        Start-Sleep -Seconds 2
    }
    if ($Health -ne 'healthy') { throw "Test container did not become healthy" }
    & $Docker cp packaging/smoke-docker.py "${Name}:/tmp/smoke.py"
    if ($LASTEXITCODE -ne 0) { throw "Copying smoke test failed" }
    & $Docker exec -e PYTHONPATH=/app $Name python /tmp/smoke.py --solvers
    if ($LASTEXITCODE -ne 0) { throw "Container smoke test failed" }
} finally {
    # Windows PowerShell 5 treats native stderr (including normal server logs) as errors.
    $LogErrorPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Docker logs $Name 2>&1 | Out-File "$Delivery/container-test.log" -Encoding utf8
    } finally {
        $ErrorActionPreference = $LogErrorPreference
        & $Docker rm -f $Name
    }
}
$PersistenceCheck = @'
import json
from pathlib import Path
from core.algorithm_settings import read_settings
from core.business_settings import read_settings as read_business
from core.location_borrowing import read_settings as read_borrowing
from core.sku_turnover import read_settings as read_turnover
from core.settings_scope import selection_scope, use_scope
from core.warehouse_config import default_warehouse

files = list(Path('/app/results/warehouse').glob('*/result.json'))
assert len(files) == 2
assert all(json.loads(path.read_text())['status'] == 'feasible' for path in files)
with use_scope(selection_scope(default_warehouse())):
    settings = read_settings()
    assert all(settings[key]['threads'] == 2 for key in ('slotting', 'picking_path'))
    assert len(read_business().rules) == 1 and read_business().rules[0].kind == 'owner'
    assert not read_borrowing().enabled and len(read_borrowing().ranges) == 1
    assert not read_turnover().enabled and read_turnover().source == 'history'
print('PASS persisted results and scoped settings after container recreation')
'@
& $Docker run --rm --mount "type=bind,source=$TestRoot/results,target=/app/results" --mount "type=bind,source=$TestRoot/config,target=/app/config" warehouse-shelve:linux-amd64 python -c $PersistenceCheck
if ($LASTEXITCODE -ne 0) { throw "Persistence verification failed" }
& $Docker save -o "$Delivery/warehouse-shelve-linux-amd64.tar" warehouse-shelve:linux-amd64
if ($LASTEXITCODE -ne 0) { throw "Docker export failed" }
Copy-Item compose.yaml "$Delivery/compose.yaml"
Copy-Item client.ini "$Delivery/client.ini"
Copy-Item packaging/deploy.sh, packaging/smoke-docker.py $Delivery
$DeployScript = Join-Path $Delivery 'deploy.sh'
[IO.File]::WriteAllText($DeployScript, [IO.File]::ReadAllText($DeployScript).Replace("`r`n", "`n"), (New-Object Text.UTF8Encoding $false))
$Hash = (Get-FileHash "$Delivery/warehouse-shelve-linux-amd64.tar" -Algorithm SHA256).Hash.ToLowerInvariant()
"$Hash  warehouse-shelve-linux-amd64.tar" | Set-Content "$Delivery/SHA256.txt" -Encoding ascii
$ArchiveFiles = @('warehouse-shelve-linux-amd64.tar', 'compose.yaml', 'client.ini', 'deploy.sh',
                  'smoke-docker.py', 'container-test.log', 'SHA256.txt')
Compress-Archive -LiteralPath ($ArchiveFiles | ForEach-Object { Join-Path $Delivery $_ }) -DestinationPath "$Delivery.zip" -Force
Write-Host "Delivery: $Delivery"
Write-Host "Archive: $Delivery.zip"
