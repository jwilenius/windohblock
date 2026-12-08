<#
.SYNOPSIS
Restores the DNS and browser settings that setup-windows.ps1 saved before it pointed this PC at windohblock.

.DESCRIPTION
The script reads the hidden file .windohblock-backup.json in your user folder, which setup-windows.ps1 wrote.
It restores the DNS servers of each saved network connection and each saved browser policy, clears the DNS cache,
and deletes the backup file.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\uninstall-windows.ps1
#>
#Requires -RunAsAdministrator
[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# setup-windows.ps1 writes this file before it changes any setting.
$BackupPath = Join-Path -Path $env:USERPROFILE -ChildPath '.windohblock-backup.json'

function Get-RequiredSettingsBackup {
    if (-not (Test-Path -Path $BackupPath)) {
        throw ("No backup at $BackupPath, so nothing was changed. " +
            'Run this script as the same user that ran setup-windows.ps1, or set DNS server assignment back to ' +
            'Automatic (DHCP) in Settings.')
    }
    return Get-Content -Path $BackupPath -Raw | ConvertFrom-Json
}

function Restore-AdapterDnsServer {
    param($AdapterBackup)

    $adapter = Get-NetAdapter | Where-Object { $_.InterfaceGuid -eq $AdapterBackup.InterfaceGuid }
    if ($null -eq $adapter) {
        Write-Warning "The network connection $($AdapterBackup.Name) no longer exists, so its DNS servers were not restored."
        return
    }

    $staticServers = @($AdapterBackup.NameServer -split '[, ]+' | Where-Object { $_ })
    if ($staticServers.Count -eq 0) {
        Set-DnsClientServerAddress -InterfaceIndex $adapter.ifIndex -ResetServerAddresses
        Write-Output "$($adapter.Name) uses the DNS servers from DHCP again."
        return
    }
    Set-DnsClientServerAddress -InterfaceIndex $adapter.ifIndex -ServerAddresses $staticServers
    Write-Output "$($adapter.Name) uses $($staticServers -join ', ') for DNS again."
}

function Restore-BrowserPolicy {
    param($PolicyBackup)

    if (-not $PolicyBackup.HadValue) {
        Remove-ItemProperty -Path $PolicyBackup.Key -Name $PolicyBackup.Name -ErrorAction SilentlyContinue
        return
    }
    if (-not (Test-Path -Path $PolicyBackup.Key)) {
        New-Item -Path $PolicyBackup.Key -Force | Out-Null
    }
    New-ItemProperty -Path $PolicyBackup.Key -Name $PolicyBackup.Name -Value $PolicyBackup.Value `
        -PropertyType $PolicyBackup.Type -Force | Out-Null
}

$backup = Get-RequiredSettingsBackup
foreach ($adapterBackup in @($backup.Adapters | Where-Object { $null -ne $_ })) {
    Restore-AdapterDnsServer -AdapterBackup $adapterBackup
}
foreach ($policyBackup in @($backup.BrowserPolicies | Where-Object { $null -ne $_ })) {
    Restore-BrowserPolicy -PolicyBackup $policyBackup
}
Write-Output 'Restored the DNS-over-HTTPS settings of Chrome, Edge and Firefox. Restart the browsers to apply them.'

Clear-DnsClientCache
Remove-Item -Path $BackupPath -Force
Write-Output "Deleted $BackupPath."
