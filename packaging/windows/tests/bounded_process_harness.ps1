[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Hang", "Exit", "Output", "Missing", "Diagnostics", "Sleep", "Grandchild")]
    [string]$Mode,
    [Parameter(Mandatory = $true)]
    [string]$Marker,
    [int]$TimeoutSeconds = 30
)

# ACL-3090: drives installer_test_common.ps1 for test_bounded_process.py. It installs
# nothing. The caller sets ACL_INSTALLER_TEST_LOGS to a temporary directory.
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "../installer_test_common.ps1")
$Pwsh = (Get-Process -Id $PID).Path
$Self = @("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File")
if ($Mode -notin @("Sleep", "Grandchild")) { Write-Host "HARNESS-START $Mode" }

switch ($Mode) {
    "Grandchild" {
        Start-Sleep -Seconds 600
    }
    "Sleep" {
        # The stub: a parent that sleeps and a grandchild that sleeps. Both carry the
        # marker in their command line, so the test can see whether they survived.
        Start-Process -FilePath $Pwsh -WindowStyle Hidden -ArgumentList @(
            ($Self + @((ConvertTo-ProcessArgument $PSCommandPath),
            "-Mode", "Grandchild", "-Marker", $Marker))) | Out-Null
        Start-Sleep -Seconds 600
    }
    "Hang" {
        $Code = Invoke-BoundedProcess -FilePath $Pwsh -NoNewWindow -TimeoutSeconds $TimeoutSeconds -Label "hang stub" `
            -ArgumentList ($Self + @($PSCommandPath, "-Mode", "Sleep", "-Marker", $Marker))
        Write-Host "EXIT=$Code (the stub was expected to time out)"
    }
    "Exit" {
        $Code = Invoke-BoundedProcess -FilePath "cmd.exe" -ArgumentList @("/c", "exit 3") -NoNewWindow `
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
        Write-InstallerDiagnostics -Reason "budget check" -BudgetSeconds 3 -LogPaths @("Z:\no\such\file.log")
        Write-Host "DIAGNOSTICS-RETURNED"
    }
}
