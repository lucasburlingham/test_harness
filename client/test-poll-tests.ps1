$ErrorActionPreference = 'Stop'
$env:HARNESS_CLIENT_KEY = 'k' * 32
$scriptPath = Join-Path $PSScriptRoot 'poll-tests.ps1'
$global:Calls = @()
$global:Revision = 'a' * 64
$global:Mismatched = $false
$global:EmptyCatalog = $false

function Invoke-RestMethod {
    param($Uri, $Method, $Headers, $MaximumRedirection)
    if ($Method -ne 'Get' -or $Headers['X-Client-Key'] -ne ('k' * 32) -or $MaximumRedirection -ne 0) {
        throw 'Incorrect polling request.'
    }
    $global:Calls += $Uri.AbsoluteUri
    if ($Uri.AbsolutePath -eq '/api/client/tests') {
        if ($global:EmptyCatalog) { return [pscustomobject]@{ tests = @() } }
        return [pscustomobject]@{ tests = @(
            [pscustomobject]@{ test_id = 1; image_version = 'other'; models = @() },
            [pscustomobject]@{ test_id = 2; image_version = 'build 1'; models = @(
                [pscustomobject]@{ laptop_model = 'Model B'; revision = $global:Revision },
                [pscustomobject]@{ laptop_model = 'Model A'; revision = $global:Revision }
            )}
        )}
    }
    if ($Uri.AbsolutePath -ne '/api/client/tests/2/tickets' -or
        $Uri.Query -notmatch 'image_version=build%201' -or $Uri.Query -notmatch 'laptop_model=Model%20A') {
        throw 'Polling selected the wrong test or did not URL-encode parameters.'
    }
    return [pscustomobject]@{
        test_id = 2; image_version = 'build 1'; laptop_model = 'Model A'
        revision = if ($global:Mismatched) { 'b' * 64 } else { $global:Revision }
        tickets = @([pscustomobject]@{ ticket_id = 10; type = 'manual'; payload = 'Check' })
    }
}

$work = & $scriptPath -ServerUrl 'https://harness.example' -ImageVersion 'build 1' -LaptopModel 'Model A' -Once
if ($global:Calls.Count -ne 2 -or $work.test_id -ne 2 -or $work.tickets[0].ticket_id -ne 10) {
    throw 'Polling did not return the matching tickets.'
}
$global:EmptyCatalog = $true
$global:Calls = @()
$work = @(& $scriptPath -ServerUrl 'https://harness.example' -ImageVersion 'build 1' -LaptopModel 'Model A' -Once)
if ($global:Calls.Count -ne 1 -or $work.Count -ne 0) {
    throw 'An empty test catalog was not handled correctly.'
}
$global:EmptyCatalog = $false
$global:Mismatched = $true
try {
    & $scriptPath -ServerUrl 'https://harness.example' -ImageVersion 'build 1' -LaptopModel 'Model A' -Once
    throw 'Mismatched revision was unexpectedly accepted.'
}
catch {
    if ($_.Exception.Message -notmatch 'mismatched or invalid') { throw }
}
try {
    & $scriptPath -ServerUrl 'http://harness.example' -ImageVersion 'build 1' -LaptopModel 'Model A' -Once
    throw 'HTTP polling was unexpectedly accepted.'
}
catch {
    if ($_.Exception.Message -notmatch 'HTTPS URL') { throw }
}
Write-Output 'PowerShell polling checks passed.'
