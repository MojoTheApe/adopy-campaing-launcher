[CmdletBinding()]
param(
    # install | uninstall | dryrun (dryrun prints the exact task XML and changes nothing)
    [ValidateSet("install", "uninstall", "dryrun")]
    [string]$Mode = "dryrun",
    # The dedicated web install (a release build or checkout of ACL), never the repo or the owner's install.
    [string]$WebInstall = "C:\ACL-Web\app",
    # Optional web data folder; default is the gateway's own %LOCALAPPDATA%\ACL-Web.
    [string]$WebRoot = "",
    # Python of the web install; default <web-install>\.venv\Scripts\pythonw.exe.
    [string]$Python = ""
)

# ACL-3098: autostart of the ACL web gateway as ONE Task Scheduler task, "At log on" of the current
# user. It touches nothing else: not the owner's ACL shortcut, not the Startup folder, not
# selected_cm.txt, not any other scheduled task, and not the owner's settings folder.
$ErrorActionPreference = "Stop"
$TaskName = "ACL Web Gateway"

function Escape-Xml([string]$Text) {
    return [System.Security.SecurityElement]::Escape($Text)
}

$User = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
if (-not $Python) { $Python = Join-Path $WebInstall ".venv\Scripts\pythonw.exe" }
$Script = Join-Path $WebInstall "serve_gateway.py"
$Arguments = '"' + $Script + '"'
if ($WebRoot) { $Arguments += ' --web-root "' + $WebRoot + '"' }

$Xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>ACL web gateway on 127.0.0.1 (Cloudflare Tunnel + Access). ACL-3098.</Description>
    <URI>\$(Escape-Xml $TaskName)</URI>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>$(Escape-Xml $User)</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>$(Escape-Xml $User)</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>3</Count>
    </RestartOnFailure>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>$(Escape-Xml $Python)</Command>
      <Arguments>$(Escape-Xml $Arguments)</Arguments>
      <WorkingDirectory>$(Escape-Xml $WebInstall)</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@

switch ($Mode) {
    "dryrun" {
        Write-Output $Xml
    }
    "install" {
        if (-not (Test-Path -LiteralPath $Script)) {
            throw "serve_gateway.py not found in $WebInstall. Put the web build there first."
        }
        Register-ScheduledTask -TaskName $TaskName -Xml $Xml -Force | Out-Null
        Write-Output "Registered '$TaskName' (at log on of $User): $Python $Arguments"
    }
    "uninstall" {
        $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($existing) {
            Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
            Write-Output "Removed '$TaskName'."
        } else {
            Write-Output "'$TaskName' is not registered."
        }
    }
}
