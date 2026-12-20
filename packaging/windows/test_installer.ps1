[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Version,
    [string]$InstallerPath = "",
    # ACL-3090: CI runs each phase as its own workflow step with its own time limit, so
    # the step list shows which phase hung. The phases share state through the disk
    # and must run in this order; "All" runs them one after another.
    [ValidateSet("Install", "Bundle", "Launcher", "StopServer", "Repair", "Uninstall", "All")]
    [string]$Phase = "All"
)

# Do not run this on a working PC: it overwrites %LOCALAPPDATA%\Programs\ACL and
# %LOCALAPPDATA%\ACL. Use a clean VM or CI.
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "installer_test_common.ps1")
# ACL-3090: every external call is bounded. On a timeout the helper prints diagnostics
# (up to 60 s) and kills the process tree (up to 10 s); the workflow step limits leave
# room for that and for the cleanup (tests/test_acl_ci_workflows.py checks it).
$InstallTimeoutSeconds = 180
$RepairTimeoutSeconds = 180
$StopServerTimeoutSeconds = 30
$UninstallTimeoutSeconds = 120
$ConsoleCheckTimeoutSeconds = 60
$LauncherTimeoutSeconds = 70
$SecondLaunchTimeoutSeconds = 10
$WatchdogMaxSeconds = 300
# Time each phase may use: its workflow step limit minus 110 s for the timeout report,
# the cleanup and the start of pwsh. Every bounded call, loop and REST call of a phase
# stops by then (Get-BoundedTimeoutSeconds), however many calls the phase makes.
$PhaseBudgetSeconds = @{
    Install = 190
    Bundle = 130
    Launcher = 130
    StopServer = 70
    Repair = 190
    Uninstall = 130
}
# As in test_bundle.ps1: keep the test offline even for a release build with an
# embedded update channel. Whitespace overrides the embedded values.
$env:ACL_RELEASES_REPO = " "
$env:ACL_UPDATE_TOKEN = " "
$ArtifactRoot = Join-Path $PSScriptRoot ".artifacts"
# The same directory the diagnostics and the evidence step read (ACL_INSTALLER_TEST_LOGS).
$LogDirectory = Get-InstallerTestLogDirectory
if (-not $InstallerPath) {
    $InstallerPath = Join-Path $ArtifactRoot "installer/Adopy-Campaign-Launcher-Setup-$Version.exe"
}
$ProgramRoot = Join-Path $env:LOCALAPPDATA "Programs/ACL"
$InstallDirectory = Join-Path $ProgramRoot "versions/$Version"
$ConfigDirectory = Join-Path $env:LOCALAPPDATA "ACL"
$Sentinel = Join-Path $ConfigDirectory "installer-preservation-sentinel.txt"
$CurrentManifest = Join-Path $ProgramRoot "current.json"
$PreservedFiles = @{}
foreach ($Name in @(".env", "ad_account_map.csv", "oauth_client.json", "token_accounts.json", "targeting_registry.json", "profile-agent.dpapi", "multilogin-preservation-fixture.txt")) {
    $PreservedFiles[$Name] = "synthetic-preservation-$Name"
}
# ACL-1358: the dashboard moves the Google token files into Windows protected
# storage (header ACLDPAPI1 + DPAPI ciphertext, current user) once it is healthy.
# That is the app, not the installer, changing the file: open it and compare the
# content, so a replaced or emptied file is still caught.
function Read-ConfigurationText([string]$Path) {
    $Bytes = [System.IO.File]::ReadAllBytes($Path)
    $Magic = [System.Text.Encoding]::ASCII.GetBytes("ACLDPAPI1`n")
    $Protected = $Bytes.Length -gt $Magic.Length
    for ($i = 0; $Protected -and $i -lt $Magic.Length; $i++) {
        if ($Bytes[$i] -ne $Magic[$i]) { $Protected = $false }
    }
    if ($Protected) {
        Add-Type -AssemblyName System.Security
        $Cipher = $Bytes[$Magic.Length..($Bytes.Length - 1)]
        $Entropy = [System.Text.Encoding]::ASCII.GetBytes("ACL-token-vault-v1")
        $Bytes = [System.Security.Cryptography.ProtectedData]::Unprotect(
            $Cipher, $Entropy, [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
    }
    return [System.Text.Encoding]::UTF8.GetString($Bytes).TrimStart([char]0xFEFF)
}
function Assert-ConfigurationPreserved {
    foreach ($Name in $PreservedFiles.Keys) {
        $Content = Read-ConfigurationText (Join-Path $ConfigDirectory $Name)
        if ($Content.Trim() -ne $PreservedFiles[$Name]) { throw "Configuration changed: $Name" }
    }
}
$GuiExecutable = Join-Path $InstallDirectory "ACL.exe"
$ConsoleExecutable = Join-Path $InstallDirectory "ACLConsole.exe"
$InstallLog = Join-Path $LogDirectory "install.log"
$RepairLog = Join-Path $LogDirectory "repair.log"
$UninstallLog = Join-Path $LogDirectory "uninstall.log"

function Invoke-Installer([string]$LogPath, [int]$TimeoutSeconds, [string]$Label) {
    $Arguments = @(
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/TASKS=desktopicon",
        "/LOG=$LogPath"
    )
    $ExitCode = Invoke-BoundedProcess -FilePath $InstallerPath -ArgumentList $Arguments `
        -TimeoutSeconds $TimeoutSeconds -Label $Label -LogPaths @($LogPath)
    if ($ExitCode -ne 0) {
        throw "Installer failed with exit code $ExitCode. See $LogPath"
    }
}

function Assert-Exists([string]$Path, [string]$Label) {
    if (-not (Test-Path $Path)) { throw "$Label not found: $Path" }
}

$StartMenuShortcut = Join-Path ([Environment]::GetFolderPath("StartMenu")) "Programs/Adopy Campaign Launcher/Open Campaign Launcher.lnk"
$SetupShortcut = Join-Path ([Environment]::GetFolderPath("StartMenu")) "Programs/Adopy Campaign Launcher/Setup Campaign Launcher.lnk"
$DesktopShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "Adopy Campaign Launcher.lnk"
$GuideShortcut = Join-Path ([Environment]::GetFolderPath("StartMenu")) "Programs/Adopy Campaign Launcher/Setup guide.lnk"

function Invoke-InstallPhase {
    Assert-Exists $InstallerPath "Installer"
    New-Item -ItemType Directory -Force -Path $ConfigDirectory | Out-Null
    Set-Content -Path $Sentinel -Value "preserve-me" -Encoding UTF8
    foreach ($Name in $PreservedFiles.Keys) {
        Set-Content (Join-Path $ConfigDirectory $Name) -Value $PreservedFiles[$Name] -Encoding UTF8
    }

    Write-Host "Installing ACL without elevation..."
    Invoke-Installer $InstallLog $InstallTimeoutSeconds "installer (install)"
    Assert-Exists $GuiExecutable "Installed GUI launcher"
    Assert-Exists $ConsoleExecutable "Installed diagnostic launcher"
    Assert-Exists $CurrentManifest "Active-version pointer"

    $Current = Get-Content $CurrentManifest -Raw | ConvertFrom-Json
    if ($Current.version -ne $Version) {
        throw "current.json reports '$($Current.version)', expected '$Version'."
    }
    if (-not ((Get-Content $Sentinel -Raw).Contains("preserve-me"))) {
        throw "Existing machine configuration was overwritten during install."
    }

    Assert-Exists $StartMenuShortcut "Start Menu shortcut"
    Assert-Exists $SetupShortcut "Setup Wizard shortcut"
    Assert-Exists $DesktopShortcut "Desktop shortcut"
    Assert-Exists $GuideShortcut "Setup guide shortcut"
    Assert-Exists (Join-Path $InstallDirectory "_internal/setup-guide.html") "Setup guide page"

    Assert-ConfigurationPreserved
}

function Invoke-BundlePhase {
    Write-Host "Proving the installed bundle does not need Python or Git on PATH..."
    $SavedPath = $env:PATH
    try {
        $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
        $ExitCode = Invoke-BoundedProcess -FilePath $ConsoleExecutable -ArgumentList @("--acl-version") -NoNewWindow `
            -TimeoutSeconds $ConsoleCheckTimeoutSeconds -Label "installed ACLConsole --acl-version"
        if ($ExitCode -ne 0) { throw "Installed version command failed without Python/Git on PATH." }
        $ExitCode = Invoke-BoundedProcess -FilePath $ConsoleExecutable -ArgumentList @("--smoke-check") -NoNewWindow `
            -TimeoutSeconds $ConsoleCheckTimeoutSeconds -Label "installed ACLConsole --smoke-check"
        if ($ExitCode -ne 0) { throw "Installed smoke check failed without Python/Git on PATH." }
        $ExitCode = Invoke-BoundedProcess -FilePath $ConsoleExecutable -ArgumentList @("--profile-agent-check") -NoNewWindow `
            -TimeoutSeconds $ConsoleCheckTimeoutSeconds -Label "installed ACLConsole synthetic profile handoff"
        if ($ExitCode -ne 0) { throw "Installed profile companion self-test failed." }
    }
    finally {
        $env:PATH = $SavedPath
    }

    Write-Host "Starting and stopping the installed backend twice..."
    for ($Attempt = 1; $Attempt -le 2; $Attempt++) {
        & (Join-Path $PSScriptRoot "test_bundle.ps1") -BundleDirectory $InstallDirectory -Port 19090
    }
}

function Invoke-LauncherPhase {
    Write-Host "Testing the normal hidden-console launcher and single-instance path..."
    $ExitCode = Invoke-BoundedProcess -FilePath $GuiExecutable -ArgumentList @("--launcher-test") `
        -TimeoutSeconds $LauncherTimeoutSeconds -Label "ACL --launcher-test"
    if ($ExitCode -ne 0) { throw "Normal launcher failed with exit code $ExitCode." }
    $Health = Invoke-RestMethod -Uri "http://127.0.0.1:9090/health" -TimeoutSec (Get-BoundedTimeoutSeconds 5)
    if ($Health.ok -ne $true -or $Health.app -ne "ACL") { throw "Normal launcher health response is invalid." }
    # ACL-1358: once the dashboard has answered /health as this version, it moves the
    # Google token file into Windows protected storage (about 15 s later).
    $TokenFile = Join-Path $ConfigDirectory "token_accounts.json"
    $Magic = [System.Text.Encoding]::ASCII.GetBytes("ACLDPAPI1`n")
    $TokenProtected = $false
    $TokenSeconds = Get-BoundedTimeoutSeconds 60
    $TokenDeadline = (Get-Date).AddSeconds($TokenSeconds)
    $TokenError = ""
    while (-not $TokenProtected) {
        # The app rewrites the file while it protects it: a locked or missing file is retried.
        try { $Head = [System.IO.File]::ReadAllBytes($TokenFile) }
        catch [System.IO.IOException] { $Head = @(); $TokenError = " Last read error: $($_.Exception.Message)" }
        $TokenProtected = $Head.Length -gt $Magic.Length
        for ($i = 0; $TokenProtected -and $i -lt $Magic.Length; $i++) {
            if ($Head[$i] -ne $Magic[$i]) { $TokenProtected = $false }
        }
        if ($TokenProtected -or (Get-Date) -ge $TokenDeadline) { break }
        Start-Sleep -Seconds 1
    }
    if (-not $TokenProtected) {
        throw "token_accounts.json was not moved to protected storage within $TokenSeconds s after the healthy start.$TokenError"
    }
    $ExitCode = Invoke-BoundedProcess -FilePath $GuiExecutable -ArgumentList @("--launcher-test") `
        -TimeoutSeconds $SecondLaunchTimeoutSeconds -Label "second ACL --launcher-test"
    if ($ExitCode -ne 0) { throw "Second launcher invocation failed with exit code $ExitCode." }
}

function Invoke-StopServerPhase {
    # The server started by the Launcher phase (an earlier step) is still running.
    $ExitCode = Invoke-BoundedProcess -FilePath $GuiExecutable -ArgumentList @("--stop-server") `
        -TimeoutSeconds $StopServerTimeoutSeconds -Label "ACL --stop-server"
    if ($ExitCode -ne 0) { throw "ACL launcher could not safely stop its own server (exit code $ExitCode)." }
    # Exit code 0 is not enough: the server must be gone from its port too.
    $PortSeconds = Get-BoundedTimeoutSeconds 10
    $PortDeadline = (Get-Date).AddSeconds($PortSeconds)
    while (Test-LocalPortListening 9090) {
        if ((Get-Date) -ge $PortDeadline) {
            throw "ACL --stop-server returned 0, but port 9090 still accepts connections after $PortSeconds s."
        }
        Start-Sleep -Seconds 1
    }
}

function Invoke-RepairPhase {
    Assert-Exists $InstallerPath "Installer"
    Assert-ConfigurationPreserved
    Write-Host "Testing repair without changing machine configuration..."
    $RepairTarget = Join-Path $InstallDirectory "_internal/src/web/static/favicon.svg"
    Assert-Exists $RepairTarget "Repair target"
    Remove-Item $RepairTarget -Force
    Invoke-Installer $RepairLog $RepairTimeoutSeconds "installer (repair)"
    Assert-Exists $RepairTarget "File restored by repair"
    if (-not ((Get-Content $Sentinel -Raw).Contains("preserve-me"))) {
        throw "Machine configuration was overwritten during repair."
    }
    Assert-ConfigurationPreserved
}

function Invoke-UninstallPhase {
    Write-Host "Uninstalling program files while preserving machine configuration..."
    $Uninstaller = Join-Path $ProgramRoot "unins000.exe"
    Assert-Exists $Uninstaller "Uninstaller"
    $ExitCode = Invoke-BoundedProcess -FilePath $Uninstaller `
        -ArgumentList @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LOG=$UninstallLog") `
        -TimeoutSeconds $UninstallTimeoutSeconds -Label "uninstaller" -LogPaths @($UninstallLog)
    if ($ExitCode -ne 0) {
        throw "Uninstall failed with exit code $ExitCode."
    }
    # The old blocking Start-Process used to wait for the uninstaller's whole process tree; the
    # bounded wait sees only unins000.exe. Give a cleanup that is still running up to
    # 30 s (or what is left of the phase budget) to remove the files before calling them left over.
    $Removed = @{
        "Version directory remains after uninstall: $InstallDirectory" = $InstallDirectory
        "current.json remains after uninstall: $CurrentManifest" = $CurrentManifest
        "Start Menu shortcut remains after uninstall." = $StartMenuShortcut
        "Setup Wizard shortcut remains after uninstall." = $SetupShortcut
        "Desktop shortcut remains after uninstall." = $DesktopShortcut
        "Setup guide shortcut remains after uninstall." = $GuideShortcut
    }
    $Deadline = (Get-Date).AddSeconds((Get-BoundedTimeoutSeconds 30))
    while ((@($Removed.Values | Where-Object { Test-Path $_ }).Count -gt 0) -and (Get-Date) -lt $Deadline) {
        Start-Sleep -Seconds 1
    }
    foreach ($Message in $Removed.Keys) {
        if (Test-Path $Removed[$Message]) { throw $Message }
    }
    Assert-Exists $Sentinel "Preserved machine configuration"

    Assert-ConfigurationPreserved
}

function Invoke-Phase([string]$Name) {
    Write-Host "ACL installer test phase $Name start"
    New-Item -ItemType Directory -Force -Path $LogDirectory | Out-Null
    $Watchdog = Start-InstallerWatchdog -Label $Name -MaxSeconds $WatchdogMaxSeconds
    Set-InstallerTestDeadline $PhaseBudgetSeconds[$Name]
    try {
        & "Invoke-$($Name)Phase"
    }
    finally {
        Set-InstallerTestDeadline 0
        Stop-InstallerWatchdog -Process $Watchdog
    }
    Write-Host "ACL installer test phase $Name OK"
}

$Phases = @("Install", "Bundle", "Launcher", "StopServer", "Repair", "Uninstall")
if ($Phase -ne "All") { $Phases = @($Phase) }
foreach ($Name in $Phases) { Invoke-Phase $Name }
if ($Phases -contains "Uninstall") {
    Write-Host "ACL installer install/launch/repair/uninstall test OK."
}
