# Print one line, "<ACLineStatus> <battery percent> <Win32_Battery.BatteryStatus>", for the M1
# acceptance run's power guard (m1_acceptance.sh, power_read).
#
# The AC line status is the primary signal (owner, 2026-10-18): GetSystemPowerStatus's
# ACLineStatus, read through SystemInformation.PowerStatus.PowerLineStatus: 0 offline, 1 online,
# 255 unknown. Win32_Battery.BatteryStatus comes second: it mixes the battery's state with the
# line's, and leaves 10 (undefined) and 11 (partially charged) unclassed, which some machines
# report on mains with charging limited. The percent is Win32_Battery.EstimatedChargeRemaining:
# PowerStatus.BatteryLifePercent is a float, printed with the locale's decimal separator ("0,99"
# on this machine), and maps an unknown level to 1.0.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Windows.Forms
$line = [int][System.Windows.Forms.SystemInformation]::PowerStatus.PowerLineStatus
$batteries = @(Get-CimInstance Win32_Battery)
if ($batteries.Count -ne 1) {
    Write-Output ("FAILED: {0} batteries, expected 1" -f $batteries.Count)
    exit 1
}
$battery = $batteries[0]
Write-Output ("{0} {1} {2}" -f $line, [int]$battery.EstimatedChargeRemaining, [int]$battery.BatteryStatus)
