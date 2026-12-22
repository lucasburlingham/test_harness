$ErrorActionPreference = 'Stop'
$scriptPath = Join-Path $PSScriptRoot 'checkout.ps1'
$destination = Join-Path ([System.IO.Path]::GetTempPath()) ('harness-check-' + [guid]::NewGuid().ToString('N'))
$env:HARNESS_CLIENT_KEY = 'k' * 32
$env:GIT_CONFIG_VALUE_0 = 'original'
$env:GIT_SSL_NO_VERIFY = '1'
$env:GIT_TRACE_REDACT = '0'
$global:GitCalls = @()
$global:MockRevision = 'a' * 40
$global:GitFailure = $false
$global:ExpectedRevision = $null

function Invoke-RestMethod {
    param($Uri, $Method, $ContentType, $Headers, $Body, $MaximumRedirection)
    if ($Uri.AbsoluteUri -ne 'https://harness.example/api/client/checkout' -or
        $Headers['X-Client-Key'] -ne ('k' * 32) -or
        $MaximumRedirection -ne 0 -or
        ($Body | ConvertFrom-Json).image_version -ne 'image-v1' -or
        ($Body | ConvertFrom-Json).commit_hash -ne $global:ExpectedRevision) {
        throw 'Checkout request was incorrect.'
    }
    return [pscustomobject]@{
        clone_url = 'https://gitlab.example/group/project.git'
        clone_username = 'oauth2'
        gitlab_token = 'test-token'
        commit_hash = $global:MockRevision
        image_version = 'image-v1'
    }
}

function git {
    $global:GitCalls += ,@($args)
    if ($env:GIT_CONFIG_VALUE_0 -notmatch '^Authorization: Basic ' -or
        $env:GIT_CONFIG_KEY_0 -ne 'http.https://gitlab.example/.extraHeader' -or
        $env:GIT_CONFIG_VALUE_1 -ne 'false' -or $env:GIT_CONFIG_VALUE_2 -ne 'true' -or
        $env:GIT_SSL_NO_VERIFY -or $env:GIT_TRACE_REDACT -ne '1') {
        throw 'Git authentication was not scoped to the GitLab origin.'
    }
    $global:LASTEXITCODE = if ($global:GitFailure) { 17 } else { 0 }
}

$output = . $scriptPath -ServerUrl 'https://harness.example' -ImageVersion 'image-v1' -Destination $destination
if ($global:GitCalls.Count -ne 2 -or $global:GitCalls[0][0] -ne 'clone' -or
    $global:GitCalls[1][0] -ne '-C' -or $global:GitCalls[1][4] -ne $global:MockRevision -or
    $env:GIT_CONFIG_VALUE_0 -ne 'original' -or $env:GIT_SSL_NO_VERIFY -ne '1' -or
    $env:GIT_TRACE_REDACT -ne '0' -or $output -notmatch 'Checked out commit') {
    throw 'Checkout or environment restoration failed.'
}
$global:ExpectedRevision = $global:MockRevision
. $scriptPath -ServerUrl 'https://harness.example' -ImageVersion 'image-v1' -Destination $destination -CommitHash $global:ExpectedRevision | Out-Null
$global:GitFailure = $true
try {
    . $scriptPath -ServerUrl 'https://harness.example' -ImageVersion 'image-v1' -Destination $destination -CommitHash $global:ExpectedRevision
    throw 'Failed clone was unexpectedly accepted.'
}
catch {
    if ($_.Exception.Message -notmatch 'Git clone failed with exit code 17' -or
        $env:GIT_CONFIG_VALUE_0 -ne 'original' -or $env:GIT_SSL_NO_VERIFY -ne '1' -or
        $env:GIT_TRACE_REDACT -ne '0') { throw }
}
try {
    . $scriptPath -ServerUrl 'http://harness.example' -ImageVersion 'image-v1' -Destination $destination
    throw 'HTTP checkout was unexpectedly accepted.'
}
catch {
    if ($_.Exception.Message -notmatch 'HTTPS URL') { throw }
}
Write-Output 'PowerShell checkout checks passed.'
