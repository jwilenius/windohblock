<#
.SYNOPSIS
Points this Windows PC at a windohblock DNS server and turns off DNS-over-HTTPS in Chrome, Edge and Firefox.

.DESCRIPTION
The script first checks that the server answers DNS lookups, so a wrong address cannot leave the PC without working DNS.
It then makes the server the only IPv4 DNS server of every physical network connection, sets browser policies that
turn off DNS-over-HTTPS, and clears the DNS cache.
With -Undo, it returns the connections to the DNS servers that DHCP hands out and removes the browser policies.

.PARAMETER DnsServer
The IPv4 address of the windohblock server, for example 192.168.1.156.

.PARAMETER InterfaceAlias
The network connections to change, as Get-NetAdapter names them.
By default the script changes every physical network connection that has IPv4 turned on, connected or not.

.PARAMETER Undo
Restores the DNS servers from DHCP and removes the browser policies.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\setup-windows.ps1 -DnsServer 192.168.1.156

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\setup-windows.ps1 -Undo
#>
#Requires -RunAsAdministrator
[CmdletBinding(DefaultParameterSetName = 'Setup')]
param(
    [Parameter(Mandatory = $true, ParameterSetName = 'Setup')]
    [ValidateScript({ $_.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork })]
    [ipaddress] $DnsServer,

    [Parameter(Mandatory = $true, ParameterSetName = 'Undo')]
    [switch] $Undo,

    [string[]] $InterfaceAlias
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$CheckName = 'github.com'
# Windows lists these site-local addresses when no IPv6 DNS server is set, and nothing answers on them.
$UnsetIpv6DnsPrefix = 'fec0:0:0:ffff::'
$BrowserDohPolicies = @(
    [pscustomobject]@{ Key = 'HKLM:\SOFTWARE\Policies\Google\Chrome'; Name = 'DnsOverHttpsMode'; Value = 'off'; Type = 'String' }
    [pscustomobject]@{ Key = 'HKLM:\SOFTWARE\Policies\Microsoft\Edge'; Name = 'DnsOverHttpsMode'; Value = 'off'; Type = 'String' }
    [pscustomobject]@{ Key = 'HKLM:\SOFTWARE\Policies\Mozilla\Firefox\DNSOverHTTPS'; Name = 'Enabled'; Value = 0; Type = 'DWord' }
    [pscustomobject]@{ Key = 'HKLM:\SOFTWARE\Policies\Mozilla\Firefox\DNSOverHTTPS'; Name = 'Locked'; Value = 1; Type = 'DWord' }
)

function Get-TargetAdapter {
    param([string[]] $Alias)

    if ($Alias) {
        return @(Get-NetAdapter -Name $Alias)
    }
    # A network card without IPv4, such as one bound to a Hyper-V virtual switch, has no DNS servers to set.
    return @(Get-NetAdapter -Physical | Where-Object { Test-Ipv4DnsClient -Adapter $_ })
}

function Test-Ipv4DnsClient {
    param($Adapter)

    $ipv4DnsEntry = Get-DnsClientServerAddress -InterfaceIndex $Adapter.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue
    return $null -ne $ipv4DnsEntry
}

function Assert-ServerAnswer {
    param([ipaddress] $Server)

    try {
        Resolve-DnsName -Name $CheckName -Server "$Server" -DnsOnly -QuickTimeout | Out-Null
    }
    catch {
        # A "name does not exist" answer still proves that the server answers, for example when it blocks the name.
        $isNameError = $_.FullyQualifiedErrorId -like 'DNS_ERROR_RCODE_NAME_ERROR,*'
        if ($isNameError) {
            return
        }
        throw "$Server does not answer DNS lookups, so no setting was changed: $($_.Exception.Message)"
    }
}

function Write-Ipv6DnsWarning {
    param($Adapter)

    $ipv6DnsEntry = Get-DnsClientServerAddress -InterfaceIndex $Adapter.ifIndex -AddressFamily IPv6 -ErrorAction SilentlyContinue
    $ipv6Servers = @($ipv6DnsEntry.ServerAddresses | Where-Object { -not $_.StartsWith($UnsetIpv6DnsPrefix) })
    if ($ipv6Servers.Count -eq 0) {
        return
    }
    Write-Warning ("$($Adapter.Name) also uses the IPv6 DNS servers $($ipv6Servers -join ', '), which bypass windohblock. " +
        'Turn off IPv6 DNS in the router, or turn off IPv6 on this connection.')
}

function Disable-BrowserDoh {
    foreach ($policy in $BrowserDohPolicies) {
        # New-Item -Force on an existing registry key deletes its values, so create only a missing key.
        if (-not (Test-Path -Path $policy.Key)) {
            New-Item -Path $policy.Key -Force | Out-Null
        }
        New-ItemProperty -Path $policy.Key -Name $policy.Name -Value $policy.Value -PropertyType $policy.Type -Force | Out-Null
    }
}

function Restore-BrowserDoh {
    foreach ($policy in $BrowserDohPolicies) {
        Remove-ItemProperty -Path $policy.Key -Name $policy.Name -ErrorAction SilentlyContinue
    }
}

function Install-Windohblock {
    param([ipaddress] $Server, $Adapters)

    Assert-ServerAnswer -Server $Server

    foreach ($adapter in $Adapters) {
        Set-DnsClientServerAddress -InterfaceIndex $adapter.ifIndex -ServerAddresses "$Server"
        Write-Output "$($adapter.Name) now uses only $Server for DNS."
        Write-Ipv6DnsWarning -Adapter $adapter
    }

    Disable-BrowserDoh
    Clear-DnsClientCache
    Write-Output 'Turned off DNS-over-HTTPS in Chrome, Edge and Firefox. Restart the browsers to apply it.'
}

function Uninstall-Windohblock {
    param($Adapters)

    foreach ($adapter in $Adapters) {
        Set-DnsClientServerAddress -InterfaceIndex $adapter.ifIndex -ResetServerAddresses
        Write-Output "$($adapter.Name) uses the DNS servers from DHCP again."
    }

    Restore-BrowserDoh
    Clear-DnsClientCache
    Write-Output 'Removed the DNS-over-HTTPS policies from Chrome, Edge and Firefox. Restart the browsers to apply it.'
}

$targetAdapters = Get-TargetAdapter -Alias $InterfaceAlias
if ($Undo) {
    Uninstall-Windohblock -Adapters $targetAdapters
}
else {
    Install-Windohblock -Server $DnsServer -Adapters $targetAdapters
}
