[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [uri]$ServerUrl,

    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$ImageVersion,

    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$Destination,

    [string]$CommitHash
)

$ErrorActionPreference = 'Stop'
if ($ServerUrl.Scheme -ne 'https' -or $ServerUrl.UserInfo -or $ServerUrl.Query -or $ServerUrl.Fragment) {
    throw 'ServerUrl must be an HTTPS URL without credentials, a query, or a fragment.'
}
if ($ImageVersion.Trim().Length -eq 0 -or $ImageVersion.Trim().Length -gt 255) {
    throw 'ImageVersion must contain 1 to 255 characters.'
}
if ($CommitHash -and $CommitHash -notmatch '^[a-fA-F0-9]{40}$') {
    throw 'CommitHash must be a full 40-character commit hash.'
}
$key = [Environment]::GetEnvironmentVariable('HARNESS_CLIENT_KEY', 'Process')
if (-not $key -or [Text.Encoding]::UTF8.GetByteCount($key) -lt 32) {
    throw 'Set HARNESS_CLIENT_KEY in the process environment to the shared client key.'
}
if (Test-Path -LiteralPath $Destination) {
    throw 'Destination already exists. Choose a new path; existing files will not be overwritten.'
}
Get-Command git -ErrorAction Stop | Out-Null

$body = @{ image_version = $ImageVersion.Trim() }
if ($CommitHash) {
    $body.commit_hash = $CommitHash
}
$endpoint = [uri]::new($ServerUrl, '/api/client/checkout')
$result = Invoke-RestMethod -Uri $endpoint -Method Post -ContentType 'application/json' -MaximumRedirection 0 `
    -Headers @{ 'X-Client-Key' = $key } -Body ($body | ConvertTo-Json -Compress)
$cloneUrl = $null
if (-not [uri]::TryCreate([string]$result.clone_url, [UriKind]::Absolute, [ref]$cloneUrl) -or
    $cloneUrl.Scheme -ne 'https' -or $cloneUrl.UserInfo -or $cloneUrl.Query -or $cloneUrl.Fragment) {
    throw 'The server returned an invalid HTTPS clone URL.'
}
if ([string]$result.commit_hash -notmatch '^[a-fA-F0-9]{40}$' -or
    ($CommitHash -and $result.commit_hash -ine $CommitHash) -or
    $result.image_version -ne $ImageVersion.Trim()) {
    throw 'The server returned an invalid or mismatched checkout revision.'
}
if (-not $result.gitlab_token -or -not $result.clone_username -or
    $result.clone_username -match '[:\r\n]' -or $result.gitlab_token -match '[\r\n]') {
    throw 'The server did not return valid GitLab checkout credentials.'
}

$names = @(
    'GIT_CONFIG_COUNT', 'GIT_CONFIG_KEY_0', 'GIT_CONFIG_VALUE_0',
    'GIT_CONFIG_KEY_1', 'GIT_CONFIG_VALUE_1', 'GIT_CONFIG_KEY_2', 'GIT_CONFIG_VALUE_2',
    'GIT_TERMINAL_PROMPT', 'GIT_SSL_NO_VERIFY', 'GIT_TRACE_CURL', 'GIT_CURL_VERBOSE', 'GIT_TRACE_REDACT'
)
$previous = @{}
foreach ($name in $names) {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
try {
    $credential = '{0}:{1}' -f $result.clone_username, $result.gitlab_token
    $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($credential))
    [Environment]::SetEnvironmentVariable('GIT_CONFIG_COUNT', '3', 'Process')
    [Environment]::SetEnvironmentVariable('GIT_CONFIG_KEY_0', "http.$($cloneUrl.GetLeftPart([UriPartial]::Authority))/.extraHeader", 'Process')
    [Environment]::SetEnvironmentVariable('GIT_CONFIG_VALUE_0', "Authorization: Basic $encoded", 'Process')
    [Environment]::SetEnvironmentVariable('GIT_CONFIG_KEY_1', 'http.followRedirects', 'Process')
    [Environment]::SetEnvironmentVariable('GIT_CONFIG_VALUE_1', 'false', 'Process')
    [Environment]::SetEnvironmentVariable('GIT_CONFIG_KEY_2', 'http.sslVerify', 'Process')
    [Environment]::SetEnvironmentVariable('GIT_CONFIG_VALUE_2', 'true', 'Process')
    [Environment]::SetEnvironmentVariable('GIT_TERMINAL_PROMPT', '0', 'Process')
    [Environment]::SetEnvironmentVariable('GIT_SSL_NO_VERIFY', $null, 'Process')
    [Environment]::SetEnvironmentVariable('GIT_TRACE_CURL', '0', 'Process')
    [Environment]::SetEnvironmentVariable('GIT_CURL_VERBOSE', '0', 'Process')
    [Environment]::SetEnvironmentVariable('GIT_TRACE_REDACT', '1', 'Process')
    & git clone --no-checkout -- $cloneUrl.AbsoluteUri $Destination
    if ($LASTEXITCODE -ne 0) {
        throw "Git clone failed with exit code $LASTEXITCODE."
    }
    & git -C $Destination checkout --detach $result.commit_hash --
    if ($LASTEXITCODE -ne 0) {
        throw "Git checkout failed with exit code $LASTEXITCODE. Inspect the destination before retrying."
    }
}
finally {
    foreach ($name in $names) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
    $credential = $null
    $encoded = $null
    $result.gitlab_token = $null
    $key = $null
}

Write-Output "Checked out commit $($result.commit_hash) to $Destination."
