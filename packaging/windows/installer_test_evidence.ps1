# ACL-3090: the always() step after the installer test phases. It records a final
# diagnostic snapshot next to the installer logs and always exits 0, so a failure here
# never hides the result of the phase that failed.
#
# It copies nothing from the install directory. The application's own logs
# (%LOCALAPPDATA%\ACL\logs) are copied only when ACL_EVIDENCE_COPY_MACHINE_LOGS is "1":
# the PR installer workflow sets it (its build has no update token). A release run only
# prints their tails to the job log, where GitHub masks secrets.
$ErrorActionPreference = "Continue"
try {
    . (Join-Path $PSScriptRoot "installer_test_common.ps1")
    $LogDirectory = Get-InstallerTestLogDirectory
    New-Item -ItemType Directory -Force -Path $LogDirectory | Out-Null
    $InstallerLogs = @("install.log", "repair.log", "uninstall.log") | ForEach-Object { Join-Path $LogDirectory $_ }
    Write-InstallerDiagnostics -Reason "evidence snapshot" -LogPaths $InstallerLogs

    $MachineLogs = Join-Path $env:LOCALAPPDATA "ACL\logs"
    if ($env:ACL_EVIDENCE_COPY_MACHINE_LOGS -eq "1") {
        if (Test-Path -LiteralPath $MachineLogs) {
            $Target = Join-Path $LogDirectory "acl-machine-logs"
            New-Item -ItemType Directory -Force -Path $Target | Out-Null
            Copy-Item -Path (Join-Path $MachineLogs "*") -Destination $Target -Recurse -Force
            $Copied = @(Get-ChildItem -LiteralPath $Target -File -Recurse -ErrorAction SilentlyContinue).Count
            if ($Copied -gt 0) {
                Write-Host "Copied $Copied application log file(s) of $MachineLogs to $Target."
            }
            else {
                Write-Host "No application log files in $MachineLogs; nothing copied."
            }
        }
        else {
            Write-Host "No application logs at $MachineLogs."
        }
    }
}
catch {
    Write-Warning "Installer test evidence is incomplete: $($_.Exception.Message)"
}
exit 0
