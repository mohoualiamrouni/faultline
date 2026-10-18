# Print one line, "<available MiB> <page file in use MiB> <page file size MiB>", for the M1
# acceptance run's host sampler (m1_acceptance.sh, windows_memory): Win32_OperatingSystem's
# FreePhysicalMemory (KiB, "physical memory currently unused and available") and
# Win32_PageFileUsage's CurrentUsage and AllocatedBaseSize (MiB), summed over page files. Run 1
# of 2026-10-18 pushed the page file to 27.7 GB while the VM swapped 3.8 GB (owner).
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$os = Get-CimInstance Win32_OperatingSystem
$usage = 0
$size = 0
foreach ($file in @(Get-CimInstance Win32_PageFileUsage)) {
    $usage += $file.CurrentUsage
    $size += $file.AllocatedBaseSize
}
Write-Output ("{0} {1} {2}" -f [int][math]::Floor($os.FreePhysicalMemory / 1024), [int]$usage, [int]$size)
