@echo off
setlocal EnableExtensions
title Install Adopy Campaign Manager
set "ACL_BOOTSTRAP_FILE=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$source = Get-Content -LiteralPath $env:ACL_BOOTSTRAP_FILE -Raw; & ([ScriptBlock]::Create(($source -split '(?m)^# ACL_POWERSHELL_BEGIN\r?$', 2)[1]))"
set "ACL_INSTALL_RC=%ERRORLEVEL%"
if not "%ACL_INSTALL_RC%"=="0" pause
exit /b %ACL_INSTALL_RC%
# ACL_POWERSHELL_BEGIN
$ErrorActionPreference = 'Stop'
# Rollout stage of the update gate; keep equal to GATE_ENFORCE in
# scripts/acl_update_gate.py (a test compares them). $true refuses a release
# whose CI run cannot be verified; ACL_UPDATE_GATE=enforce can only tighten.
$AclGateEnforce = $false

# Standalone bootstrap: this entire file can be sent to a new campaign manager.
# No restart loop and no dependency on scripts from an unverified checkout.
function Update-AclPath {
    $parts = @([Environment]::GetEnvironmentVariable('Path', 'Machine'),
               [Environment]::GetEnvironmentVariable('Path', 'User'), $env:Path)
    $env:Path = ($parts | Where-Object { $_ }) -join ';'
}

function Invoke-AclProbe([string]$Executable, [string[]]$ProbeArgs) {
    $oldPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $output = & $Executable @ProbeArgs 2>$null
        return @{ Code = $LASTEXITCODE; Output = ($output -join "`n").Trim() }
    } finally { $ErrorActionPreference = $oldPreference }
}

function Find-AclPython {
    $candidates = @()
    $command = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($command) { $candidates += $command.Source }
    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($launcher) {
        foreach ($version in @('-3.13', '-3.12', '-3.11')) {
            $probe = Invoke-AclProbe $launcher.Source @($version, '-c', 'import sys; print(sys.executable)')
            if ($probe.Code -eq 0 -and $probe.Output) { $candidates += [string]$probe.Output }
        }
    }
    foreach ($root in @('HKCU:\Software\Python\PythonCore', 'HKLM:\Software\Python\PythonCore', 'HKLM:\Software\WOW6432Node\Python\PythonCore')) {
        foreach ($version in @(Get-ChildItem $root -ErrorAction SilentlyContinue | Sort-Object PSChildName -Descending)) {
            $key = Get-Item ($version.PSPath + '\InstallPath') -ErrorAction SilentlyContinue
            if ($key) { $candidates += Join-Path ($key.GetValue('')) 'python.exe' }
        }
    }
    foreach ($pattern in @("$env:LOCALAPPDATA\Programs\Python\Python*\python.exe", "$env:ProgramFiles\Python*\python.exe")) {
        $candidates += @(Get-Item $pattern -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $_.FullName })
    }
    foreach ($candidate in ($candidates | Select-Object -Unique)) {
        if ($candidate -match '\\WindowsApps\\' -or !(Test-Path -LiteralPath $candidate)) { continue }
        $probe = Invoke-AclProbe $candidate @('-c', 'import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)')
        if ($probe.Code -eq 0) { return $candidate }
    }
    return $null
}

function Find-AclGit {
    $candidates = @()
    $command = Get-Command git.exe -ErrorAction SilentlyContinue
    if ($command) { $candidates += $command.Source }
    $candidates += @("$env:ProgramFiles\Git\cmd\git.exe", "$env:LOCALAPPDATA\Programs\Git\cmd\git.exe")
    foreach ($candidate in ($candidates | Select-Object -Unique)) {
        if (!(Test-Path -LiteralPath $candidate)) { continue }
        $probe = Invoke-AclProbe $candidate @('--version')
        if ($probe.Code -eq 0) { return $candidate }
    }
    return $null
}

function Install-AclDependency([string]$Id) {
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if (!$winget) {
        throw "Missing $Id and winget is unavailable. Install Python 3.11+ from python.org and Git from git-scm.com, then run this file again. Existing Python/Git do not require winget."
    }
    Write-Host "Installing $Id ..."
    & $winget.Source install --id $Id -e --accept-source-agreements --accept-package-agreements | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "Installation of $Id failed or was cancelled (exit $LASTEXITCODE). Fix it and rerun this file." }
    Update-AclPath
}

function Get-AclTools {
    Update-AclPath
    $python = Find-AclPython
    if (!$python) {
        Install-AclDependency 'Python.Python.3.13'
        $python = Find-AclPython
        if (!$python) { throw 'Python installation finished but a working Python 3.11+ was not found. Restart Windows or repair Python, then rerun this file.' }
    }
    $git = Find-AclGit
    if (!$git) {
        Install-AclDependency 'Git.Git'
        $git = Find-AclGit
        if (!$git) { throw 'Git installation finished but git.exe was not found. Restart Windows or repair Git, then rerun this file.' }
    }
    # install_acl.bat invokes python/git by name; pin them to the verified tools.
    $env:Path = (Split-Path $python) + ';' + (Split-Path $git) + ';' + $env:Path
    return @{ Python = $python; Git = $git }
}

function Assert-AclStopped {
    # serve.py may have been launched with a relative path, so cwd cannot be
    # inferred from CommandLine. Conservatively stop for any ACL-style server.
    $servers = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
        $_.Name -match '^(pythonw?|acl).*\.exe$' -and
        ($_.CommandLine -match '(^|[\s"\\/])serve\.py([\s"]|$)' -or $_.CommandLine -match 'src\.web\.app:app')
    })
    $listener = @(Get-NetTCPConnection -State Listen -LocalPort 9090 -ErrorAction SilentlyContinue)
    if ($servers.Count -or $listener.Count) {
        throw 'ACL or another service is running (server/port 9090). Close the ACL launcher and finish any RPA job, then rerun the installer. No checkout or dependencies were changed.'
    }
}

function Invoke-AclGit([string]$Git, [string]$Target, [string[]]$GitArgs) {
    $output = & $Git -C $Target @GitArgs 2>&1
    if ($LASTEXITCODE -ne 0) { throw "Git failed ($($GitArgs -join ' ')): $output" }
    return ($output -join "`n").Trim()
}

function Invoke-AclBounded([string]$Executable, [string[]]$ProcessArgs) {
    # A download with a time limit (ACL-3222): git itself would wait for ever on
    # a silent network. On timeout git and its helpers are stopped.
    $seconds = 180
    if ($env:ACL_GIT_FETCH_TIMEOUT_S -match '^[1-9][0-9]*$') { $seconds = [int]$env:ACL_GIT_FETCH_TIMEOUT_S }
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $Executable
    $info.Arguments = (@($ProcessArgs | ForEach-Object { '"' + ($_ -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"' }) -join ' ')
    $info.UseShellExecute = $false
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $process = [Diagnostics.Process]::Start($info)
    try {
        $out = $process.StandardOutput.ReadToEndAsync()
        $err = $process.StandardError.ReadToEndAsync()
        if (!$process.WaitForExit($seconds * 1000)) {
            & taskkill.exe /T /F /PID $process.Id 2>&1 | Out-Null
            return @{ Code = 124; Output = @("no answer within $seconds seconds") }
        }
        $process.WaitForExit()
        return @{ Code = $process.ExitCode; Output = @(($out.Result + "`n" + $err.Result) -split "`n") }
    } finally { $process.Dispose() }
}

function Invoke-AclGitNoPrompt([string]$Git, [string]$Target, [string[]]$GitArgs) {
    # Every network git call (clone, fetch) goes through here and can never ask
    # for a login (ACL-3221, same rules as ACL-3205/ACL-3211 and
    # scripts/acl_update_gate.py): GIT_TERMINAL_PROMPT=0 closes the console
    # prompt, GCM_INTERACTIVE=never keeps Git Credential Manager to stored
    # logins, the askpass programs are dropped and core.askPass emptied, and ssh
    # runs in BatchMode (the user's own ssh command is kept, picked the way git
    # picks it; a bare GIT_SSH such as plink is left alone). The settings live
    # only for this one call. A refusal ends in one plain message; nothing is
    # changed by a failed download.
    $names = @('GIT_TERMINAL_PROMPT', 'GCM_INTERACTIVE', 'GIT_ASKPASS', 'SSH_ASKPASS', 'GIT_SSH_COMMAND')
    $saved = @{}
    foreach ($name in $names) { $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
    $oldPreference = $ErrorActionPreference
    $lines = @()
    $code = 1
    try {
        $ErrorActionPreference = 'Continue'
        $where = @()
        if ($Target) { $where = @('-C', $Target) }
        $ssh = [string]$saved['GIT_SSH_COMMAND']
        if (!$ssh) {
            $configured = & $Git @where config --get core.sshCommand 2>$null
            if ($LASTEXITCODE -eq 0 -and $configured) { $ssh = (@($configured) -join ' ').Trim() }
        }
        if (!$ssh -and ![Environment]::GetEnvironmentVariable('GIT_SSH', 'Process')) { $ssh = 'ssh' }
        $env:GIT_TERMINAL_PROMPT = '0'; $env:GCM_INTERACTIVE = 'never'
        [Environment]::SetEnvironmentVariable('GIT_ASKPASS', $null, 'Process')
        [Environment]::SetEnvironmentVariable('SSH_ASKPASS', $null, 'Process')
        if ($ssh) { $env:GIT_SSH_COMMAND = "$ssh -o BatchMode=yes" }
        if ($GitArgs[0] -eq 'fetch') {
            $result = Invoke-AclBounded $Git (@($where) + @('-c', 'core.askPass=') + $GitArgs)
            $output = $result.Output
            $code = $result.Code
        } else {
            $output = & $Git @where -c 'core.askPass=' @GitArgs 2>&1
            $code = $LASTEXITCODE
        }
        $lines = @($output | ForEach-Object { "$_".Trim() } | Where-Object { $_ })
    } finally {
        $ErrorActionPreference = $oldPreference
        foreach ($name in $names) { [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process') }
    }
    if ($code -ne 0) {
        $detail = ''
        if ($lines.Count) { $detail = ' Git said: ' + $lines[-1] }
        throw ("Could not download the ACL release from GitHub: access was refused or the connection failed (git $($GitArgs[0]), exit $code).$detail " +
            'No sign-in window was opened and nothing was changed; an existing ACL install is untouched. ' +
            'Sign in to GitHub on this PC (Git Credential Manager) or check the connection, then run this file again.')
    }
    return ($lines -join "`n")
}

# The project's repository; keep equal to SOURCE in src/github_repos.py (a test
# compares them). Get-AclAcceptedRepos adds its previous names (PREVIOUS_SOURCES
# there), so a clone made before a rename still updates and release tags made
# before it still link valid CI runs.
function Get-AclRepoName { 'maragents/adopy-campaing-launcher' }
function Get-AclAcceptedRepos { @((Get-AclRepoName), 'MojoTheApe/adopy-campaing-launcher') }
# GitHub's id of the same repository; keep equal to SOURCE_ID in src/github_repos.py
# (a test compares them). Unlike the name it survives a transfer (ACL-3191).
function Get-AclRepoId { 1346243985 }
function Get-AclApiBase { 'https://api.github.com' }

# True for an API repository object that is this project: its id, or an accepted
# name in any letter case. A name that merely ends like ours is not.
function Test-AclSourceRepository($Repository) {
    if (!$Repository) { return $false }
    $id = $Repository.id
    if (($id -is [int] -or $id -is [long]) -and [long]$id -eq (Get-AclRepoId)) { return $true }
    $name = [string]$Repository.full_name
    foreach ($accepted in (Get-AclAcceptedRepos)) { if ($name -and $name -ieq $accepted) { return $true } }
    return $false
}

# True when an existing install's origin is this project under an accepted name.
function Test-AclOrigin([string]$Remote) {
    foreach ($name in (Get-AclAcceptedRepos)) {
        $quoted = [regex]::Escape($name)
        if ($Remote -match "^https://github\.com/$quoted(?:\.git)?/?$" -or
            $Remote -match "^git@github\.com:$quoted(?:\.git)?$") { return $true }
    }
    return $false
}

function Get-AclGitHubToken([string]$Git, [string]$Target) {
    # Same sources as scripts/acl_update_gate.py. The clone's stored Git
    # credential is read with every prompt disabled (terminal, GCM window and
    # askpass programs): a missing one means "nothing to verify with", not a login window.
    if ($env:ACL_UPDATE_GATE_TOKEN) { return $env:ACL_UPDATE_GATE_TOKEN.Trim() }
    $names = @('GIT_TERMINAL_PROMPT', 'GCM_INTERACTIVE', 'GIT_ASKPASS', 'SSH_ASKPASS')
    $saved = @{}
    foreach ($name in $names) { $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
    $oldPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $env:GIT_TERMINAL_PROMPT = '0'; $env:GCM_INTERACTIVE = 'never'
        [Environment]::SetEnvironmentVariable('GIT_ASKPASS', $null, 'Process')
        [Environment]::SetEnvironmentVariable('SSH_ASKPASS', $null, 'Process')
        # ACL-3176: asked for every accepted name, the current one first; a clone made
        # before a rename may store it under the previous path (GCM useHttpPath).
        # One failed lookup never hides the next name.
        foreach ($repoName in (Get-AclAcceptedRepos)) {
            try {
                $query = "protocol=https`nhost=github.com`npath=$repoName.git`n`n"
                $answer = $query | & $Git -C $Target -c 'core.askPass=' credential fill 2>$null
                if ($LASTEXITCODE -ne 0) { continue }
                foreach ($line in @($answer)) {
                    if ($line -like 'password=*' -and $line.Substring(9).Trim()) { return $line.Substring(9).Trim() }
                }
            } catch {
                Write-Warning "Stored GitHub credential for $repoName could not be read."
            }
        }
    } catch {
    } finally {
        $ErrorActionPreference = $oldPreference
        foreach ($name in $names) { [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process') }
    }
    foreach ($value in @($env:GH_TOKEN, $env:GITHUB_TOKEN)) { if ($value) { return $value.Trim() } }
    return ''
}

function Test-AclApiHost([Uri]$Next, [Uri]$Api) {
    # ACL-3191: ordinal comparison of the parsed parts. PowerShell -eq/-ne on
    # strings is culture-aware and ignores characters such as U+0640, so
    # "api.git<U+0640>hub.com" would compare equal to a foreign IDN host.
    return ([string]::Equals($Next.Scheme, $Api.Scheme, [StringComparison]::Ordinal) -and
        [string]::Equals($Next.IdnHost, $Api.IdnHost, [StringComparison]::OrdinalIgnoreCase) -and
        $Next.Port -eq $Api.Port -and [string]::IsNullOrEmpty($Next.UserInfo))
}

function Invoke-AclGitHubApi([string]$Token, [string]$Path) {
    # @{ Code = HTTP status (0 = unreachable); Body = parsed JSON on 200 }.
    # Only the status leaves this function: never the request or its token.
    # ACL-3191: after a transfer GitHub answers the old path with a redirect, and
    # PowerShell 5.1 drops the Authorization header when it follows one. Redirects
    # are therefore followed here, only within the API host, with the token.
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $apiUri = [Uri](Get-AclApiBase)
    $api = $apiUri.GetLeftPart('Authority')
    $uri = "$api/repos/$(Get-AclRepoName)$Path"
    for ($hop = 0; $hop -lt 4; $hop++) {
        $response = $null
        try {
            $request = [Net.HttpWebRequest]::Create($uri)
            $request.AllowAutoRedirect = $false
            $request.Timeout = 20000; $request.ReadWriteTimeout = 20000
            $request.Accept = 'application/vnd.github+json'; $request.UserAgent = 'acl-installer'
            $request.Headers['Authorization'] = "Bearer $Token"
            $request.Headers['X-GitHub-Api-Version'] = '2022-11-28'
            try { $response = $request.GetResponse() } catch [Net.WebException] {
                $response = $_.Exception.Response
                if (!$response) { return @{ Code = 0; Body = $null } }
            }
            $code = [int]$response.StatusCode
            if (@(301, 302, 307, 308) -contains $code) {
                $location = [string]$response.Headers['Location']
                if (!$location) { return @{ Code = $code; Body = $null } }
                $next = [Uri]::new([Uri]$uri, $location)
                if (!(Test-AclApiHost $next $apiUri)) { return @{ Code = $code; Body = $null } }
                $uri = $next.AbsoluteUri
                continue
            }
            if ($code -ne 200) { return @{ Code = $code; Body = $null } }
            $reader = New-Object IO.StreamReader($response.GetResponseStream(), [Text.Encoding]::UTF8)
            try { $text = $reader.ReadToEnd() } finally { $reader.Dispose() }
            return @{ Code = 200; Body = ($text | ConvertFrom-Json) }
        } catch {
            return @{ Code = 0; Body = $null }
        } finally {
            if ($response) { $response.Close() }
        }
    }
    return @{ Code = 0; Body = $null }
}

function Test-AclCiRun($Run, [string]$RunId, [string]$Sha) {
    # The API, not the tag text, decides: this repository, ci.yml on main,
    # the exact tagged commit, completed with success.
    if (!$Run) { return 'no API answer' }
    if ([string]$Run.id -cne $RunId) { return 'is not the linked run' }
    if (!(Test-AclSourceRepository $Run.repository)) { return 'belongs to another repository' }
    if ([string]$Run.path -cne '.github/workflows/ci.yml') { return 'is not the CI workflow' }
    if ([string]$Run.head_sha -cne $Sha) { return 'was not run on the tagged commit' }
    if ([string]$Run.head_branch -cne 'main') { return 'did not run on main' }
    if (@('push', 'workflow_dispatch') -notcontains [string]$Run.event) { return 'was not a push/dispatch run' }
    if ([string]$Run.status -cne 'completed' -or [string]$Run.conclusion -cne 'success') { return 'did not succeed' }
    return ''
}

function Get-AclCiVerdict([string]$Git, [string]$Target, [string]$RunId, [string]$Sha) {
    # verified / rejected (the API says no) / unverified (nothing to check with),
    # the same three outcomes as scripts/acl_update_gate.py.
    $token = Get-AclGitHubToken $Git $Target
    if (!$token) { return @{ Verdict = 'unverified'; Why = 'could not be verified: no GitHub credential on this machine' } }
    $run = Invoke-AclGitHubApi $token "/actions/runs/$RunId"
    if ($run.Code -eq 200) {
        $why = Test-AclCiRun $run.Body $RunId $Sha
        if ($why) { return @{ Verdict = 'rejected'; Why = $why } }
        return @{ Verdict = 'verified'; Why = '' }
    }
    if ($run.Code -eq 404) {
        # A missing run is a made-up link only if the same token sees the repository.
        $repo = Invoke-AclGitHubApi $token ''
        if ($repo.Code -eq 200 -and (Test-AclSourceRepository $repo.Body)) {
            return @{ Verdict = 'rejected'; Why = 'does not exist in the repository (not a real run)' }
        }
    }
    if ($run.Code) { return @{ Verdict = 'unverified'; Why = "could not be verified: GitHub answered HTTP $($run.Code)" } }
    return @{ Verdict = 'unverified'; Why = 'could not be verified: GitHub API is unreachable' }
}

function Assert-AclFastForward([string]$Git, [string]$Target, [bool]$FreshInstall, [string]$Sha) {
    # An existing install may only move forward to the chosen release (HEAD
    # already being that commit is fine); git exits 1 when it has diverged.
    if (!$FreshInstall) { Invoke-AclGit $Git $Target @('merge-base', '--is-ancestor', 'HEAD', $Sha) | Out-Null }
}

function Get-AclRelease([string]$Git, [string]$Target, [bool]$FreshInstall) {
    # Same checks as scripts/acl_update_gate.py, but the NEWEST valid release
    # reachable from origin/main wins: main may be ahead of the last promoted
    # release (its delivery run pending or cancelled) and the update gate simply
    # waits for that. Candidates are annotated acl-release-* tags merged into
    # main, newest first; each one's linked CI run must be confirmed by the
    # GitHub API (head_sha = the TAG's commit) and an existing install must be
    # able to fast-forward to it. Nothing to verify with (no token, 401/403,
    # offline) falls back to the tag's own record with a warning, unless
    # $AclGateEnforce or ACL_UPDATE_GATE=enforce.
    $mainSha = Invoke-AclGit $Git $Target @('rev-parse', 'origin/main^{commit}')
    if ($mainSha -notmatch '^[0-9a-f]{40}$') { throw 'Cannot resolve the production release.' }
    if (!$FreshInstall) {
        $dirty = Invoke-AclGit $Git $Target @('status', '--porcelain', '--untracked-files=no')
        if ($dirty) { throw 'Tracked local changes present. Save/review them before updating ACL.' }
    }
    $enforce = $AclGateEnforce -or (([string]$env:ACL_UPDATE_GATE).Trim() -eq 'enforce')
    $problems = @()
    # ACL-3191 (G1): any owner, our repository name; the API answer decides whose run it is.
    $repoNames = @(Get-AclAcceptedRepos | ForEach-Object { [regex]::Escape(($_ -split '/', 2)[1]) } | Select-Object -Unique)
    $runLink = 'https://github\.com/[A-Za-z0-9][A-Za-z0-9._-]*/(?:' + ($repoNames -join '|') + ')/actions/runs/(\d+)\b'
    $tags = (Invoke-AclGit $Git $Target @('tag', '--merged', $mainSha, '--list', 'acl-release-*', '--sort=-*committerdate')) -split "`n"
    foreach ($tag in $tags) {
        $tag = $tag.Trim()
        if (!$tag) { continue }
        if ((Invoke-AclGit $Git $Target @('cat-file', '-t', $tag)) -ne 'tag') { continue }
        $sha = Invoke-AclGit $Git $Target @('rev-parse', "$tag^{commit}")
        if ($sha -notmatch '^[0-9a-f]{40}$') { continue }
        $annotation = Invoke-AclGit $Git $Target @('cat-file', '-p', $tag)
        if ($annotation -notmatch "(?m)^object $sha`$") { continue }
        $runIds = @([regex]::Matches($annotation, $runLink, 'IgnoreCase') | ForEach-Object { $_.Groups[1].Value } | Select-Object -Unique)
        if (!$runIds.Count) { $problems += "$tag links no CI run of $(Get-AclRepoName)"; continue }
        $rejected = @(); $unverified = @()
        foreach ($runId in $runIds) {
            $result = Get-AclCiVerdict $Git $Target $runId $sha
            if ($result.Verdict -eq 'verified') { Assert-AclFastForward $Git $Target $FreshInstall $sha; return @{ Sha = $sha; Tag = $tag; Run = $runId; Unverified = '' } }
            if ($result.Verdict -eq 'rejected') { $rejected += "CI run $runId $($result.Why)" } else { $unverified += "CI run $runId $($result.Why)" }
        }
        if ($rejected.Count) { $problems += "$tag " + (($rejected + $unverified) -join '; '); continue }
        $reason = $unverified -join '; '
        if ($enforce) { $problems += "$tag $reason (enforced)"; continue }
        if ($annotation -notmatch '(?i)\bsuccess\b') { $problems += "$tag $reason; the tag does not record success either"; continue }
        Assert-AclFastForward $Git $Target $FreshInstall $sha
        Write-Warning "CI not verified for ${tag}: $reason. Installing on the release tag's own record (see docs/RELEASE_TRUST.md)."
        return @{ Sha = $sha; Tag = $tag; Run = ''; Unverified = $reason }
    }
    $detail = ''
    if ($problems.Count) { $detail = ' (' + ($problems -join '; ') + ')' }
    throw "Production has no verified annotated ACL release tag with a successful CI run$detail. Nothing will be installed from an unverified commit."
}

# The install folder; a function so the harness can point it at a scratch folder.
function Get-AclInstallFolder { Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'ACL' }

function Install-Acl {
    $repo = 'https://github.com/' + (Get-AclRepoName) + '.git'
    $target = Get-AclInstallFolder
    Write-Host "Adopy Campaign Manager - installing into $target"
    Assert-AclStopped
    $tools = Get-AclTools
    $fresh = !(Test-Path -LiteralPath (Join-Path $target '.git'))
    if ($fresh -and (Test-Path -LiteralPath $target)) {
        throw "$target already exists but is not an ACL installation. Nothing was changed. Choose another folder for those files before retrying."
    }
    $checkout = $target
    if ($fresh) { $checkout = Join-Path ([IO.Path]::GetTempPath()) ('acl-install-' + [guid]::NewGuid().ToString('N')) }
    try {
        if ($fresh) {
            # Start from production even though GitHub's default is a feature.
            Invoke-AclGitNoPrompt $tools.Git $null @('clone', '--quiet', '--no-checkout', '--branch', 'main', $repo, $checkout) | Out-Null
        } else {
            $remote = Invoke-AclGit $tools.Git $checkout @('remote', 'get-url', 'origin')
            if (!(Test-AclOrigin $remote)) {
                throw 'This folder has a different Git origin; refusing to update it.'
            }
        }
        Invoke-AclGitNoPrompt $tools.Git $checkout @('fetch', '--quiet', 'origin', 'main:refs/remotes/origin/main', '--tags') | Out-Null
        $release = Get-AclRelease $tools.Git $checkout $fresh
        Assert-AclStopped
        Write-Host "Installing release $($release.Tag) ($($release.Sha))"
        Invoke-AclGit $tools.Git $checkout @('checkout', '--quiet', '--detach', $release.Sha) | Out-Null
        if ($fresh) { Move-Item -LiteralPath $checkout -Destination $target }
    } finally {
        # Only this invocation's disposable clone is removed; never the install.
        if ($fresh -and (Test-Path -LiteralPath $checkout)) { Remove-Item -LiteralPath $checkout -Recurse -Force }
    }
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $target 'scripts\install_dashboard_shortcut.ps1')
    if ($LASTEXITCODE -ne 0) { Write-Warning 'Desktop shortcut could not be created; use start_dashboard.bat.' }
    & (Join-Path $target 'install_acl.bat')
    if ($LASTEXITCODE -ne 0) { throw "ACL setup did not pass (exit $LASTEXITCODE). See the checks above." }
}

try {
    Install-Acl
    exit 0
} catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
