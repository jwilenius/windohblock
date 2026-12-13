<#
.SYNOPSIS
Points this Windows PC at a windohblock DNS server and turns off DNS-over-HTTPS in Chrome, Edge and Firefox.

.DESCRIPTION
The script first checks that the server answers DNS lookups, so a wrong address cannot leave the PC without working DNS.
It then saves the current DNS and browser policy settings in the hidden file .windohblock-backup.json in your user
folder, makes the server the only IPv4 DNS server of every physical network connection, sets browser policies that
turn off DNS-over-HTTPS, and clears the DNS cache.
uninstall-windows.ps1 restores the saved settings.

.PARAMETER DnsServer
The IPv4 address of the windohblock server, the address that start-server.sh printed on the server.
When omitted, the script reads the address from server-address.txt next to this script, a file that
start-server.sh writes on the server, so copy that file to the PC together with the scripts.

.PARAMETER InterfaceAlias
The network connections to change, as Get-NetAdapter names them.
By default the script changes every physical network connection that has IPv4 turned on, connected or not.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\setup-windows.ps1

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\setup-windows.ps1 -DnsServer 10.10.10.50
#>
#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [Parameter(Mandatory = $false)]
    [ValidateScript({ $_.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork })]
    [ipaddress] $DnsServer,

    [string[]] $InterfaceAlias
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($null -eq $DnsServer) {
    $addressFile = Join-Path -Path $PSScriptRoot -ChildPath 'server-address.txt'
    if (-not (Test-Path -Path $addressFile)) {
        throw 'No server address given. Pass -DnsServer with the address that start-server.sh printed on the server, or copy server-address.txt from the server next to this script.'
    }
    $addressText = (Get-Content -Path $addressFile -Raw).Trim()
    if (-not [ipaddress]::TryParse($addressText, [ref]$DnsServer)) {
        throw "server-address.txt does not hold an IPv4 address: '$addressText'."
    }
    Write-Output "Using the windohblock server at $DnsServer, read from server-address.txt."
}
else {
    Write-Output "Using the windohblock server at $DnsServer, given with -DnsServer."
}

$CheckName = 'github.com'
# uninstall-windows.ps1 reads this file and restores the settings in it.
$BackupPath = Join-Path -Path $env:USERPROFILE -ChildPath '.windohblock-backup.json'
# A non-empty NameServer value under an interface's key holds the DNS servers set by hand, and empty means DHCP.
$TcpipInterfacesKey = 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces'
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

function Get-AdapterBackup {
    param($Adapter, [ipaddress] $Server)

    $interfaceKey = Join-Path -Path $TcpipInterfacesKey -ChildPath $Adapter.InterfaceGuid
    $interfaceSettings = Get-ItemProperty -Path $interfaceKey -Name 'NameServer' -ErrorAction SilentlyContinue
    $nameServer = ''
    if ($null -ne $interfaceSettings) {
        $nameServer = $interfaceSettings.NameServer
    }
    # A connection that already uses only the server was set up earlier without a backup, so restore DHCP for it.
    $isAlreadyServer = $nameServer.Trim() -eq "$Server"
    if ($isAlreadyServer) {
        $nameServer = ''
    }
    return [pscustomobject]@{ Name = $Adapter.Name; InterfaceGuid = $Adapter.InterfaceGuid; NameServer = $nameServer }
}

function Get-PolicyBackup {
    param($Policy)

    $currentSettings = Get-ItemProperty -Path $Policy.Key -Name $Policy.Name -ErrorAction SilentlyContinue
    if ($null -eq $currentSettings) {
        return [pscustomobject]@{ Key = $Policy.Key; Name = $Policy.Name; HadValue = $false; Value = $null; Type = $null }
    }
    $valueKind = (Get-Item -Path $Policy.Key).GetValueKind($Policy.Name).ToString()
    return [pscustomobject]@{ Key = $Policy.Key; Name = $Policy.Name; HadValue = $true; Value = $currentSettings.($Policy.Name); Type = $valueKind }
}

function Read-SettingsBackup {
    if (-not (Test-Path -Path $BackupPath)) {
        return $null
    }
    return Get-Content -Path $BackupPath -Raw | ConvertFrom-Json
}

function Save-SettingsBackup {
    param($Adapters, [ipaddress] $Server)

    # An existing backup holds the settings from before the first setup, so a second run keeps them and adds only
    # connections that the backup does not list yet.
    $backup = Read-SettingsBackup
    if ($null -eq $backup) {
        $policyBackups = @($BrowserDohPolicies | ForEach-Object { Get-PolicyBackup -Policy $_ })
        $backup = [pscustomobject]@{ Adapters = @(); BrowserPolicies = $policyBackups }
    }

    $savedAdapters = @($backup.Adapters | Where-Object { $null -ne $_ })
    $savedGuids = @($savedAdapters | ForEach-Object { $_.InterfaceGuid })
    $newAdapters = @($Adapters | Where-Object { $savedGuids -notcontains $_.InterfaceGuid })
    $backup.Adapters = $savedAdapters + @($newAdapters | ForEach-Object { Get-AdapterBackup -Adapter $_ -Server $Server })

    $backup | ConvertTo-Json -Depth 4 | Set-Content -Path $BackupPath -Encoding UTF8 -Force
    $backupFile = Get-Item -Path $BackupPath -Force
    $backupFile.Attributes = $backupFile.Attributes -bor [System.IO.FileAttributes]::Hidden
    Write-Output "Saved the previous settings in $BackupPath."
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

function Install-Windohblock {
    param([ipaddress] $Server, $Adapters)

    Assert-ServerAnswer -Server $Server
    Save-SettingsBackup -Adapters $Adapters -Server $Server

    foreach ($adapter in $Adapters) {
        Set-DnsClientServerAddress -InterfaceIndex $adapter.ifIndex -ServerAddresses "$Server"
        Write-Output "$($adapter.Name) now uses only $Server for DNS."
        Write-Ipv6DnsWarning -Adapter $adapter
    }

    Disable-BrowserDoh
    Clear-DnsClientCache
    Write-Output 'Turned off DNS-over-HTTPS in Chrome, Edge and Firefox. Restart the browsers to apply it.'
}

$targetAdapters = Get-TargetAdapter -Alias $InterfaceAlias
Install-Windohblock -Server $DnsServer -Adapters $targetAdapters
