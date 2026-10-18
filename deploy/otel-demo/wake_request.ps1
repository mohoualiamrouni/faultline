# Hold a Windows execution-state request (system and display required) for as long as stdin
# stays open: the M1 acceptance run keeps the write end of a pipe until it ends. Run 1 of
# 2026-10-18 was lost to modern standby, which this machine enters when its screen turns off,
# sleep set to Never or not (docs/ENVIRONMENT.md, "Modern standby").
#
#   powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File <this file> <pipe
#
# The request lives with the thread that made it, so the process must stay alive, and it ends
# when stdin closes, whether the run finished, was killed, or the VM went away. Killing the WSL
# side of an interop process does not kill the Windows process (tested 2026-10-18).
#
# SetThreadExecutionState returns the previous state, and 0 on failure. A non-zero return does
# not prove the request is set: PowerShell 5.1 reads 0x80000003 as a negative Int32, and a null
# flags value made a first draft return 0x80000000 while setting nothing (2026-10-18). So the
# call is made twice, and the second return, the state after the first call, must equal the
# flags. Both values are printed for the run's log.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$source = @"
using System.Runtime.InteropServices;
public static class Wake {
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern uint SetThreadExecutionState(uint flags);
}
"@
Add-Type -TypeDefinition $source

[uint32]$ES_CONTINUOUS = 2147483648   # 0x80000000: the request holds until the thread ends or resets it
[uint32]$ES_SYSTEM_REQUIRED = 1       # 0x00000001: no idle sleep
[uint32]$ES_DISPLAY_REQUIRED = 2      # 0x00000002: no display off, the trigger of modern standby here
[uint32]$flags = $ES_CONTINUOUS -bor $ES_SYSTEM_REQUIRED -bor $ES_DISPLAY_REQUIRED

$before = [Wake]::SetThreadExecutionState($flags)
$now = [Wake]::SetThreadExecutionState($flags)
if ($before -eq 0 -or $now -ne $flags) {
    Write-Output ("FAILED: SetThreadExecutionState(0x{0:X8}) returned 0x{1:X8}, then 0x{2:X8}" -f $flags, $before, $now)
    exit 1
}
Write-Output ("HELD: SetThreadExecutionState(0x{0:X8}) returned 0x{1:X8}; the state is now 0x{2:X8}" -f $flags, $before, $now)

$null = [Console]::In.ReadLine()
Write-Output "RELEASED: stdin closed"
