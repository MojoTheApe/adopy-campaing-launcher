[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Hang", "Exit", "Output", "Missing", "Diagnostics", "SectionHang", "SectionStreams",
        "MachineLogs", "Args", "Port", "Sleep", "Grandchild")]
    [string]$Mode,
    [Parameter(Mandatory = $true)]
    [string]$Marker,
    [int]$TimeoutSeconds = 30,
    [int]$BudgetSeconds = 60,
    # Hang only: set a step deadline this many seconds ahead (0 = none).
    [int]$DeadlineSeconds = 0,
    # Start the stub the way the installer, the uninstaller and ACL.exe are started:
    # without -NoNewWindow (ShellExecute).
    [switch]$Windowed
)

# ACL-3090: drives installer_test_common.ps1 for test_bounded_process.py. It installs
# nothing. The caller sets ACL_INSTALLER_TEST_LOGS (and for MachineLogs LOCALAPPDATA)
# to temporary directories.
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "../installer_test_common.ps1")
$Pwsh = (Get-Process -Id $PID).Path
$Self = @("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File")
if ($Mode -notin @("Sleep", "Grandchild")) { Write-Host "HARNESS-START $Mode" }
$Window = @{}
if (-not $Windowed) { $Window.NoNewWindow = $true }

switch ($Mode) {
    # The stubs sleep 90 s, not longer: if the timeout path ever breaks, the call returns
    # by itself well inside the test's own 120 s bound instead of hanging the suite.
    "Grandchild" {
        Start-Sleep -Seconds 90
    }
    "Sleep" {
        # The stub: a parent that sleeps and a grandchild that sleeps. Both carry the
        # marker in their command line, so the test can see whether they survived.
        Start-Process -FilePath $Pwsh -WindowStyle Hidden -ArgumentList @(
            ($Self + @((ConvertTo-ProcessArgument $PSCommandPath),
            "-Mode", "Grandchild", "-Marker", $Marker))) | Out-Null
        Start-Sleep -Seconds 90
    }
    "Hang" {
        if ($DeadlineSeconds -gt 0) { Set-InstallerTestDeadline $DeadlineSeconds }
        $Code = Invoke-BoundedProcess -FilePath $Pwsh @Window -TimeoutSeconds $TimeoutSeconds -Label "hang stub" `
            -ArgumentList ($Self + @($PSCommandPath, "-Mode", "Sleep", "-Marker", $Marker))
        Write-Host "EXIT=$Code (the stub was expected to time out)"
    }
    "Exit" {
        $Code = Invoke-BoundedProcess -FilePath "cmd.exe" -ArgumentList @("/c", "exit 3") @Window `
            -TimeoutSeconds $TimeoutSeconds -Label "exit stub"
        Write-Host "EXIT=$Code TYPE=$($Code.GetType().FullName)"
    }
    "Output" {
        $OutputPath = Join-Path $env:ACL_INSTALLER_TEST_LOGS "output-stub.txt"
        $Code = Invoke-BoundedProcess -FilePath "cmd.exe" -ArgumentList @("/c", "echo $Marker") `
            -TimeoutSeconds $TimeoutSeconds -Label "output stub" -OutputPath $OutputPath
        Write-Host "EXIT=$Code TYPE=$($Code.GetType().FullName)"
        Write-Host "FILE=$((Get-Content -Raw $OutputPath).Trim())"
    }
    "Missing" {
        $Code = Invoke-BoundedProcess -FilePath (Join-Path $env:ACL_INSTALLER_TEST_LOGS "no-such-program.exe") `
            -TimeoutSeconds $TimeoutSeconds -Label "missing stub"
        Write-Host "EXIT=$Code"
    }
    "Diagnostics" {
        Write-InstallerDiagnostics -Reason "budget check" -BudgetSeconds $BudgetSeconds `
            -LogPaths @((Join-Path $env:ACL_INSTALLER_TEST_LOGS "no-such-file.log"))
        Write-Host "DIAGNOSTICS-RETURNED"
    }
    "SectionHang" {
        $Clock = [System.Diagnostics.Stopwatch]::StartNew()
        $Text = Invoke-DiagnosticSection -Script "Start-Sleep 90 # $Marker" -TimeoutSeconds $TimeoutSeconds
        Write-Host "SECTION=$Text SECONDS=$([int]$Clock.Elapsed.TotalSeconds)"
    }
    "SectionStreams" {
        # A progress record on stderr is not a failure; a real error is.
        $Progress = Invoke-DiagnosticSection -TimeoutSeconds $TimeoutSeconds -Script (
            '$ProgressPreference = "Continue"; Write-Progress -Activity acl3090 -Status working -PercentComplete 50; ' +
            'Start-Sleep -Milliseconds 300; Write-Progress -Activity acl3090 -Completed; "progress-done"')
        Write-Host "PROGRESS=[$Progress]"
        $Failed = Invoke-DiagnosticSection -TimeoutSeconds $TimeoutSeconds -Script '"before-error"; Write-Error "acl3090-boom"'
        Write-Host "ERROR=[$Failed]"
    }
    "Port" {
        Write-Host "LISTENING=$(Test-LocalPortListening ([int]$Marker))"
    }
    "MachineLogs" {
        Write-InstallerDiagnostics -Reason "machine logs check" -BudgetSeconds $BudgetSeconds
        Write-Host "DIAGNOSTICS-RETURNED"
    }
    "Args" {
        # Prints each argument the child receives, to check ConvertTo-ProcessArgument.
        $Printer = Join-Path $env:ACL_INSTALLER_TEST_LOGS "print args.ps1"
        Set-Content -Path $Printer -Value 'foreach ($a in $args) { "ARG=[$a]" }' -Encoding utf8
        $OutputPath = Join-Path $env:ACL_INSTALLER_TEST_LOGS "args.txt"
        $Code = Invoke-BoundedProcess -FilePath $Pwsh -TimeoutSeconds $TimeoutSeconds -Label "args stub" `
            -OutputPath $OutputPath -ArgumentList ($Self + @($Printer, "a b", 'x"y', 'C:\d e\', "plain"))
        Write-Host "EXIT=$Code"
    }
}
