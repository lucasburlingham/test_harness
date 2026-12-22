[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [uri]$ServerUrl,
    [Parameter(Mandatory = $true)]
    [string]$ImageVersion,
    [Parameter(Mandatory = $true)]
    [string]$LaptopModel,
    [ValidateRange(1, 3600)]
    [int]$IntervalSeconds = 5,
    [switch]$Once
)

$ErrorActionPreference = 'Stop'
if ($ServerUrl.Scheme -ne 'https' -or $ServerUrl.UserInfo -or $ServerUrl.Query -or $ServerUrl.Fragment) {
    throw 'ServerUrl must be an HTTPS URL without credentials, a query, or a fragment.'
}
if (-not $ImageVersion.Trim() -or $ImageVersion.Trim().Length -gt 255 -or
    -not $LaptopModel.Trim() -or $LaptopModel.Trim().Length -gt 255) {
    throw 'ImageVersion and LaptopModel must contain 1 to 255 characters.'
}
$ImageVersion = $ImageVersion.Trim()
$LaptopModel = $LaptopModel.Trim()
$key = [Environment]::GetEnvironmentVariable('HARNESS_CLIENT_KEY', 'Process')
if (-not $key -or [Text.Encoding]::UTF8.GetByteCount($key) -lt 32) {
    throw 'Set HARNESS_CLIENT_KEY in the process environment to the shared client key.'
}
$headers = @{ 'X-Client-Key' = $key }
$endpoint = [uri]::new($ServerUrl, '/api/client/tests')

do {
    $catalog = Invoke-RestMethod -Uri $endpoint -Method Get -Headers $headers -MaximumRedirection 0
    if ($null -eq $catalog -or $null -eq $catalog.tests) {
        throw 'The server returned an invalid test catalog.'
    }
    foreach ($test in $catalog.tests) {
        if ($test.image_version -cne $ImageVersion) { continue }
        foreach ($model in $test.models) {
            if ($model.laptop_model -cne $LaptopModel) { continue }
            if ([string]$test.test_id -notmatch '^[1-9][0-9]*$' -or
                [string]$model.revision -notmatch '^[a-f0-9]{64}$') {
                throw 'The server returned an invalid test ID or revision.'
            }
            $query = 'image_version={0}&laptop_model={1}&revision={2}' -f `
                [uri]::EscapeDataString($ImageVersion), [uri]::EscapeDataString($LaptopModel), $model.revision
            $workUrl = [uri]::new($ServerUrl, "/api/client/tests/$($test.test_id)/tickets?$query")
            $work = Invoke-RestMethod -Uri $workUrl -Method Get -Headers $headers -MaximumRedirection 0
            if ([string]$work.test_id -cne [string]$test.test_id -or
                $work.image_version -cne $ImageVersion -or $work.laptop_model -cne $LaptopModel -or
                $work.revision -cne $model.revision -or $null -eq $work.tickets) {
                throw 'The server returned mismatched or invalid test work.'
            }
            Write-Output $work
        }
    }
    if (-not $Once) { Start-Sleep -Seconds $IntervalSeconds }
} while (-not $Once)
