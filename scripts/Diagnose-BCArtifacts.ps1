param(
    [Parameter(Mandatory = $true)]
    [string] $InstanceId,

    [Parameter(Mandatory = $true)]
    [string] $Category
)

$ErrorActionPreference = 'Stop'
Import-Module "$PSScriptRoot\BenchmarkUtils.psm1" -DisableNameChecking
Import-Module BcContainerHelper -DisableNameChecking

function Format-DiagnosticUri {
    param([uri] $Uri)

    # Do not log query strings (which can contain SAS tokens) or credentials.
    return "$($Uri.Scheme)://$($Uri.Authority)$($Uri.AbsolutePath)"
}

$version = Get-BCBenchEntryVersion -InstanceId $InstanceId -Category $Category
$config = Get-BCBenchArtifactConfig -Category $Category -Version $version
$helper = Get-Module BcContainerHelper
$artifactUri = [uri] $config.artifactUrl
$platformUri = [System.UriBuilder]::new($artifactUri)
$platformUri.Path = $artifactUri.AbsolutePath.Substring(0, $artifactUri.AbsolutePath.LastIndexOf('/')) + '/platform'

Write-Host "Entry: $InstanceId; BC version: $version; BcContainerHelper: $($helper.Version)"
Write-Host 'Probing the application artifact and the default platform candidate; an application manifest may select a different platform.'

$handler = [System.Net.Http.HttpClientHandler]::new()
$handler.AllowAutoRedirect = $false
$client = [System.Net.Http.HttpClient]::new($handler)
$client.Timeout = [timespan]::FromSeconds(15)
try {
    foreach ($uri in @($artifactUri, $platformUri.Uri)) {
        Write-Host "Configured URL: $(Format-DiagnosticUri $uri)"
        $downloadUri = [uri] (& $helper {
            param($Url)

            if ($bcContainerHelperConfig.artifactDownloadConnections -gt 0) {
                ReplaceCDN -sourceUrl $Url
            }
            else {
                $Url
            }
        } $uri.AbsoluteUri)
        Write-Host "Download URL: $(Format-DiagnosticUri $downloadUri)"
        $proxy = [System.Net.Http.HttpClient]::DefaultProxy
        $bypassed = $proxy.IsBypassed($downloadUri)
        Write-Host "Proxy bypassed: $bypassed"
        if (-not $bypassed) {
            Write-Host "Proxy endpoint: $(Format-DiagnosticUri ($proxy.GetProxy($downloadUri)))"
        }

        # Headers-only completion bounds downloads even if the server ignores Range.
        $request = [System.Net.Http.HttpRequestMessage]::new([System.Net.Http.HttpMethod]::Get, $downloadUri)
        $request.Headers.Range = [System.Net.Http.Headers.RangeHeaderValue]::new(0, 0)
        $response = $null
        try {
            $response = $client.SendAsync($request, [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead).GetAwaiter().GetResult()
            Write-Host "HTTP status: $([int]$response.StatusCode)"
            foreach ($header in @('x-ms-error-code', 'x-ms-request-id', 'x-azure-ref', 'x-cache', 'Via', 'Server')) {
                if ($response.Headers.Contains($header)) {
                    Write-Host "${header}: $($response.Headers.GetValues($header) -join ', ')"
                }
            }
            if ($response.Headers.Location) {
                $location = [uri]::new($downloadUri, $response.Headers.Location)
                Write-Host "Redirect target (not followed): $(Format-DiagnosticUri $location)"
            }
            if (-not $response.IsSuccessStatusCode) {
                Write-Warning "Artifact probe returned HTTP $([int]$response.StatusCode); normal setup will still run."
            }
        }
        catch {
            Write-Warning "Artifact probe failed ($($_.Exception.GetBaseException().GetType().FullName)); normal setup will still run."
        }
        finally {
            if ($null -ne $response) { $response.Dispose() }
            $request.Dispose()
        }
    }
}
finally {
    $client.Dispose()
}
