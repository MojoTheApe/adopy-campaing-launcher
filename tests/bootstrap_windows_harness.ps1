param([string]$Bootstrap)
$ErrorActionPreference = 'Stop'
$source = Get-Content -LiteralPath $Bootstrap -Raw
$payload = ($source -split '(?m)^# ACL_POWERSHELL_BEGIN\r?$', 2)[1]
$tokens=$null; $errors=$null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($payload, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
# Load definitions only: tests must never launch a real installer or browser.
foreach ($node in $ast.EndBlock.Statements) {
    if ($node -is [System.Management.Automation.Language.FunctionDefinitionAst]) {
        . ([ScriptBlock]::Create($node.Extent.Text))
    }
}
function Assert($Condition, $Message) { if (!$Condition) { throw $Message } }
function Expect-Failure([ScriptBlock]$Body, [string]$Pattern) {
    try { & $Body } catch { Assert ($_.Exception.Message -match $Pattern) "Unexpected error: $_"; return }
    throw "Expected refusal: $Pattern"
}

# Test each scenario in its own scope so overrides cannot leak to the next one.
& {
    function Update-AclPath {}
    function Find-AclPython { 'C:\Python313\python.exe' }
    function Find-AclGit { 'C:\Git\cmd\git.exe' }
    function Install-AclDependency { throw 'winget must not be used when tools exist' }
    $tools = Get-AclTools
    Assert ($tools.Python -eq 'C:\Python313\python.exe') 'Manual Python not reused'
    Assert ($env:Path.StartsWith('C:\Python313;C:\Git\cmd;')) 'Verified tools must win over stale PATH'
}
& {
    function Update-AclPath {}
    $script:pythonChecks = 0
    $script:installs = @()
    function Find-AclPython { $script:pythonChecks++; if ($script:pythonChecks -gt 1) { 'C:\NewPython\python.exe' } }
    function Find-AclGit { 'C:\Git\git.exe' }
    function Install-AclDependency([string]$Id) { $script:installs += $Id }
    $tools = Get-AclTools
    Assert ($tools.Python -eq 'C:\NewPython\python.exe') 'Python must be resolved again after install'
    Assert ($script:installs.Count -eq 1) 'Dependency should be installed once'
}
& {
    function Update-AclPath {}
    function Find-AclPython { $null }
    $script:installs = 0
    function Install-AclDependency { $script:installs++ }
    Expect-Failure { Get-AclTools } 'working Python'
    Assert ($script:installs -eq 1) 'Missing PATH must not start an infinite reinstall loop'
}
& {
    function Update-AclPath {}
    function Find-AclPython { $null }
    function Install-AclDependency { throw 'Installation cancelled' }
    function Find-AclGit { throw 'must not continue after Python failure' }
    Expect-Failure { Get-AclTools } 'cancelled'
}
& {
    function Get-Command { $null }
    Expect-Failure { Install-AclDependency 'Python.Python.3.13' } 'winget is unavailable'
}
& {
    function Get-CimInstance { @([pscustomobject]@{Name='python.exe';CommandLine='python serve.py --port 9090'}) }
    function Get-NetTCPConnection { @() }
    Expect-Failure { Assert-AclStopped } 'running'
}
& {
    function Get-CimInstance { @() }
    function Get-NetTCPConnection { @([pscustomobject]@{LocalPort=9090}) }
    Expect-Failure { Assert-AclStopped } 'running'
}

# Real, isolated Git repo: check the release gate against actual object types.
$temp = Join-Path ([IO.Path]::GetTempPath()) ('acl-bootstrap-test-' + [guid]::NewGuid().ToString('N'))
$git = (Get-Command git.exe).Source
try {
    New-Item -ItemType Directory -Path $temp | Out-Null
    & $git -C $temp init --quiet
    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid commit --allow-empty --quiet -m fixture
    $sha = (& $git -C $temp rev-parse HEAD).Trim()
    & $git -C $temp update-ref refs/remotes/origin/main $sha

    # ACL-1357: a fake GitHub API. Every scenario sets what the token and the
    # API answer; nothing here reaches the network or the machine's credentials.
    function New-FakeRun([hashtable]$Change) {
        $run = @{ id = 123; repository = @{ full_name = (Get-AclRepoName) }; path = '.github/workflows/ci.yml'
                  head_sha = $sha; head_branch = 'main'; event = 'push'; status = 'completed'; conclusion = 'success' }
        foreach ($key in $Change.Keys) { $run[$key] = $Change[$key] }
        return [pscustomobject]$run
    }
    $realTokenLookup = ${function:Get-AclGitHubToken}
    $realApi = ${function:Invoke-AclGitHubApi}
    function Get-AclGitHubToken { 'test-token' }
    function Invoke-AclGitHubApi { throw 'scenario must define the API' }

    Expect-Failure { Get-AclRelease $git $temp $true } 'no verified annotated'
    & $git -C $temp tag acl-release-test
    Expect-Failure { Get-AclRelease $git $temp $true } 'no verified annotated'
    & $git -C $temp tag -d acl-release-test | Out-Null
    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-test -m 'unverified release'
    Expect-Failure { Get-AclRelease $git $temp $true } 'no verified annotated'
    & $git -C $temp tag -d acl-release-test | Out-Null
    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-test -m 'CI success https://github.com/org/repo/actions/runs/123'
    & { function Invoke-AclGitHubApi { throw 'another repository must not reach the API' }
        Expect-Failure { Get-AclRelease $git $temp $true } 'links no CI run' }
    & $git -C $temp tag -d acl-release-test | Out-Null
    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-test -m 'CI success https://github.com/maragents/adopy-campaing-launcher/actions/runs/123'

    # Verified by the API.
    & { function Invoke-AclGitHubApi { @{ Code = 200; Body = (New-FakeRun @{}) } }
        $release = Get-AclRelease $git $temp $true
        Assert ($release.Sha -eq $sha) 'Annotated release must select its exact commit'
        Assert ($release.Run -eq '123' -and !$release.Unverified) 'Release must name the verified run' }

    # ACL-3138 / ACL-3191 (G1): a tag that links a run under any owner of our
    # repository name reaches the API, and the API answer decides: our repository id,
    # or an accepted name. Another repository name never reaches the API.
    $previousName = 'OldOwnerExample/adopy-campaing-launcher'
    $orgName = 'NewOrgExample/adopy-campaing-launcher'
    foreach ($owner in @('OldOwnerExample', 'NewOrgExample', "x$((Get-AclRepoName).Split('/')[0])")) {
        & $git -C $temp tag -d acl-release-test | Out-Null
        & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-test -m "CI success https://github.com/$owner/adopy-campaing-launcher/actions/runs/123"
        # The moved repository: GitHub answers the new name and the same id.
        & { function Invoke-AclGitHubApi { @{ Code = 200; Body = (New-FakeRun @{ repository = [pscustomobject]@{ id = 1346243985; full_name = $orgName } }) } }
            $release = Get-AclRelease $git $temp $true
            Assert ($release.Sha -eq $sha -and $release.Run -eq '123' -and !$release.Unverified) "A run of our moved repository must verify ($owner)" }
        # Another repository with the same name: rejected, in every mode.
        & { function Invoke-AclGitHubApi { @{ Code = 200; Body = (New-FakeRun @{ repository = [pscustomobject]@{ id = 999; full_name = "$owner/adopy-campaing-launcher" } }) } }
            Expect-Failure { Get-AclRelease $git $temp $true } 'another repository' }
    }
    & $git -C $temp tag -d acl-release-test | Out-Null
    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-test -m "CI success https://github.com/$previousName/actions/runs/123"
    & { function Get-AclAcceptedRepos { @((Get-AclRepoName), $previousName) }
        function Invoke-AclGitHubApi { @{ Code = 200; Body = (New-FakeRun @{}) } }
        $release = Get-AclRelease $git $temp $true
        Assert ($release.Sha -eq $sha -and $release.Run -eq '123') 'A previous-name run link must verify after a rename' }
    foreach ($link in @("https://github.com/$(Get-AclRepoName)-fork/actions/runs/123", 'https://github.com/OldOwnerExample/another-repository/actions/runs/123')) {
        & $git -C $temp tag -d acl-release-test | Out-Null
        & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-test -m "CI success $link"
        & { function Get-AclAcceptedRepos { @((Get-AclRepoName), $previousName) }
            function Invoke-AclGitHubApi { throw 'another repository name must not reach the API' }
            Expect-Failure { Get-AclRelease $git $temp $true } 'links no CI run' }
    }
    # With two accepted names the run link stays one group under https://github.com/:
    # a current-name link still yields its run id, a previous name on another host
    # never reaches the API (R1210A T1).
    & $git -C $temp tag -d acl-release-test | Out-Null
    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-test -m "CI success https://evil.example/$previousName/actions/runs/123"
    & { function Get-AclAcceptedRepos { @((Get-AclRepoName), $previousName) }
        function Invoke-AclGitHubApi { throw 'another host must not reach the API' }
        Expect-Failure { Get-AclRelease $git $temp $true } 'links no CI run' }
    & $git -C $temp tag -d acl-release-test | Out-Null
    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-test -m "CI success https://github.com/$(Get-AclRepoName)/actions/runs/123"
    & { function Get-AclAcceptedRepos { @((Get-AclRepoName), $previousName) }
        function Invoke-AclGitHubApi { @{ Code = 200; Body = (New-FakeRun @{}) } }
        $release = Get-AclRelease $git $temp $true
        Assert ($release.Sha -eq $sha -and $release.Run -eq '123') 'A current-name run link must verify with two accepted names' }
    & $git -C $temp tag -d acl-release-test | Out-Null
    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-test -m 'CI success https://github.com/MojoTheApe/adopy-campaing-launcher/actions/runs/123'

    # ACL-3192, names exactly as shipped: a clone and a release tag made before the
    # transfer to maragents. GitHub now answers the new name and the same id.
    foreach ($url in @('https://github.com/MojoTheApe/adopy-campaing-launcher.git', 'git@github.com:MojoTheApe/adopy-campaing-launcher.git')) {
        Assert (Test-AclOrigin $url) "A clone made before the transfer was refused: $url"
    }
    foreach ($url in @('https://github.com/ThirdOwnerExample/adopy-campaing-launcher.git', 'https://github.com/xMojoTheApe/adopy-campaing-launcher.git',
                       'https://github.com/MojoTheApe/adopy-campaing-launcher-fork.git')) {
        Assert (!(Test-AclOrigin $url)) "Foreign origin accepted: $url"
    }
    & { function Invoke-AclGitHubApi { @{ Code = 200; Body = (New-FakeRun @{ repository = [pscustomobject]@{ id = 1346243985; full_name = 'maragents/adopy-campaing-launcher' } }) } }
        $release = Get-AclRelease $git $temp $true
        Assert ($release.Sha -eq $sha -and $release.Run -eq '123' -and !$release.Unverified) 'A tag made before the transfer must verify' }

    # ACL-3138: the origin check accepts the project under its current name and,
    # after a rename, its previous one; never another owner or host.
    foreach ($url in @("https://github.com/$(Get-AclRepoName)", "https://github.com/$(Get-AclRepoName).git/",
                       "git@github.com:$(Get-AclRepoName).git")) {
        Assert (Test-AclOrigin $url) "Own origin refused: $url"
    }
    foreach ($url in @("https://github.com/$previousName.git", "https://github.com/x$(Get-AclRepoName).git",
                       "https://github.com/$(Get-AclRepoName)-fork.git", "https://evil.example/https://github.com/$(Get-AclRepoName).git",
                       "git@github.com:x$(Get-AclRepoName)", "https://git.example.com/$(Get-AclRepoName).git",
                       "evilgit@github.com:$(Get-AclRepoName).git")) {
        Assert (!(Test-AclOrigin $url)) "Foreign origin accepted: $url"
    }
    & { function Get-AclAcceptedRepos { @((Get-AclRepoName), $previousName) }
        Assert (Test-AclOrigin "https://github.com/$previousName.git") 'Previous-name origin refused after a rename'
        Assert (Test-AclOrigin "git@github.com:$previousName") 'Previous-name ssh origin refused after a rename'
        Assert (!(Test-AclOrigin 'https://github.com/ThirdOwnerExample/adopy-campaing-launcher.git')) 'Third owner accepted' }

    # Definite negatives: refused in every mode.
    foreach ($case in @(
            @{ Change = @{ conclusion = 'failure' }; Why = 'did not succeed' },
            @{ Change = @{ repository = @{ full_name = 'attacker/fork' } }; Why = 'another repository' },
            @{ Change = @{ head_sha = ('c' * 40) }; Why = 'tagged commit' },
            @{ Change = @{ path = '.github/workflows/release.yml' }; Why = 'CI workflow' },
            @{ Change = @{ head_branch = 'stage' }; Why = 'main' },
            @{ Change = @{ event = 'pull_request' }; Why = 'push/dispatch' })) {
        & { function Invoke-AclGitHubApi { @{ Code = 200; Body = (New-FakeRun $case.Change) } }
            Expect-Failure { Get-AclRelease $git $temp $true } $case.Why }
    }
    & { function Invoke-AclGitHubApi([string]$Token, [string]$Path) {
            if ($Path) { @{ Code = 404 } } else { @{ Code = 200; Body = [pscustomobject]@{ full_name = (Get-AclRepoName) } } } }
        Expect-Failure { Get-AclRelease $git $temp $true } 'not a real run' }
    # ACL-3191: the visibility check uses the same rule: our id under the new name.
    & { function Invoke-AclGitHubApi([string]$Token, [string]$Path) {
            if ($Path) { @{ Code = 404 } } else { @{ Code = 200; Body = [pscustomobject]@{ id = 1346243985; full_name = 'NewOrgExample/adopy-campaing-launcher' } } } }
        Expect-Failure { Get-AclRelease $git $temp $true } 'not a real run' }
    & { function Invoke-AclGitHubApi([string]$Token, [string]$Path) {
            if ($Path) { @{ Code = 404 } } else { @{ Code = 200; Body = [pscustomobject]@{ id = 999; full_name = 'NewOrgExample/adopy-campaing-launcher' } } } }
        $release = Get-AclRelease $git $temp $true 3>$null
        Assert ($release.Unverified -match 'HTTP 404') 'another visible repository must not turn a 404 into a rejection' }

    # ACL-3191: the repository rule itself. The API's id is a number; a string or a
    # name that merely ends like ours is not ours.
    foreach ($case in @(
            @{ Repo = [pscustomobject]@{ id = 1346243985; full_name = 'NewOrgExample/adopy-campaing-launcher' }; Ours = $true },
            @{ Repo = [pscustomobject]@{ full_name = (Get-AclRepoName).ToUpper() }; Ours = $true },
            @{ Repo = [pscustomobject]@{ id = 999; full_name = 'NewOrgExample/adopy-campaing-launcher' }; Ours = $false },
            @{ Repo = [pscustomobject]@{ id = '1346243985'; full_name = 'NewOrgExample/adopy-campaing-launcher' }; Ours = $false },
            @{ Repo = [pscustomobject]@{ full_name = "x$(Get-AclRepoName)" }; Ours = $false },
            @{ Repo = $null; Ours = $false })) {
        Assert ((Test-AclSourceRepository $case.Repo) -eq $case.Ours) "repository rule: $($case.Repo | ConvertTo-Json -Compress)"
    }

    # ACL-3191 (G4): after a transfer the run lookup is answered with a 301. PowerShell
    # 5.1 drops the token when it follows one itself, so the installer follows it with
    # the token, and only within the API host. A local stub plays the API.
    function Start-AclApiStub([string]$Redirect, [int]$Requests = 2) {
        $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
        $listener.Start()
        $port = $listener.LocalEndpoint.Port
        $runJson = (New-FakeRun @{ repository = [pscustomobject]@{ id = 1346243985; full_name = 'NewOrgExample/adopy-campaing-launcher' } }) | ConvertTo-Json -Compress -Depth 4
        $shell = [PowerShell]::Create()
        $null = $shell.AddScript({
            param($listener, $port, $runJson, $redirect, $requests)
            $seen = @()
            $listener.Server.ReceiveTimeout = 15000
            for ($i = 0; $i -lt $requests; $i++) {
                $wait = $listener.BeginAcceptTcpClient($null, $null)
                if (!$wait.AsyncWaitHandle.WaitOne(15000)) { break }
                $client = $listener.EndAcceptTcpClient($wait)
                $stream = $client.GetStream()
                $reader = New-Object IO.StreamReader($stream)
                $lines = @()
                while (($line = $reader.ReadLine())) { $lines += $line }
                $auth = [bool]($lines | Where-Object { $_ -ceq 'Authorization: Bearer test-token' })
                $seen += "$($lines[0]) auth=$auth"
                if ($lines[0] -match '^GET /repos/') {
                    $location = $redirect.Replace('{port}', [string]$port)
                    $resp = "HTTP/1.1 301 Moved Permanently`r`nLocation: $location`r`nContent-Length: 0`r`nConnection: close`r`n`r`n"
                } elseif ($auth) {
                    $resp = "HTTP/1.1 200 OK`r`nContent-Type: application/json`r`nContent-Length: $($runJson.Length)`r`nConnection: close`r`n`r`n$runJson"
                } else {
                    $resp = "HTTP/1.1 401 Unauthorized`r`nContent-Length: 0`r`nConnection: close`r`n`r`n"
                }
                $bytes = [Text.Encoding]::UTF8.GetBytes($resp)
                $stream.Write($bytes, 0, $bytes.Length); $stream.Flush(); $client.Close()
            }
            $listener.Stop()
            $seen
        }).AddArgument($listener).AddArgument($port).AddArgument($runJson).AddArgument($Redirect).AddArgument($Requests)
        return @{ Port = $port; Shell = $shell; Async = $shell.BeginInvoke() }
    }
    function Stop-AclApiStub($Stub) {
        try { return @($Stub.Shell.EndInvoke($Stub.Async)) } finally { $Stub.Shell.Dispose() }
    }
    $stub = Start-AclApiStub 'http://127.0.0.1:{port}/repositories/1346243985/actions/runs/123'
    try {
        & { ${function:Invoke-AclGitHubApi} = $realApi
            function Get-AclApiBase { "http://127.0.0.1:$($stub.Port)" }
            $release = Get-AclRelease $git $temp $true
            Assert ($release.Sha -eq $sha -and $release.Run -eq '123' -and !$release.Unverified) "A redirected run lookup must verify with the token: $($release.Unverified)" }
    } finally { $seen = Stop-AclApiStub $stub }
    Assert ($seen.Count -eq 2 -and $seen[0] -like 'GET /repos/*/actions/runs/123 * auth=True' -and $seen[1] -like 'GET /repositories/1346243985/actions/runs/123 * auth=True') "stub saw: $($seen -join ' / ')"
    # A redirect to another host is not followed: the token never leaves the API host.
    $stub = Start-AclApiStub 'http://localhost:{port}/repositories/1346243985/actions/runs/123' 1
    try {
        & { ${function:Invoke-AclGitHubApi} = $realApi
            function Get-AclApiBase { "http://127.0.0.1:$($stub.Port)" }
            $release = Get-AclRelease $git $temp $true 3>$null
            Assert ($release.Unverified -match 'HTTP 301') "A redirect off the API host must stay unverified: $($release.Unverified)" }
    } finally { $seen = Stop-AclApiStub $stub }
    Assert ($seen.Count -eq 1) "the token must not follow a redirect to another host: $($seen -join ' / ')"
    # ACL-3191 F1: the host is compared ordinally on its parsed parts. A culture-aware
    # string comparison ignores U+0640, so this IDN host (api.xn--github-roi.com) once
    # compared equal to api.github.com and would have received the token.
    $tatweel = [string][char]0x0640
    $apiUri = [Uri]'https://api.github.com'
    Assert ((([Uri]::new($apiUri, "https://api.git${tatweel}hub.com/x")).GetLeftPart('Authority') -ne $apiUri.GetLeftPart('Authority')) -eq $false) 'premise: a culture-aware -ne misses U+0640'
    foreach ($case in @(
            @{ Location = "https://api.git${tatweel}hub.com/x"; Same = $false },
            @{ Location = 'https://user@api.github.com/x'; Same = $false },
            @{ Location = 'https://api.github.com:8443/x'; Same = $false },
            @{ Location = 'http://api.github.com/x'; Same = $false },
            @{ Location = 'https://api.github.com.example.com/x'; Same = $false },
            @{ Location = 'https://API.GitHub.com/repositories/1/actions/runs/2'; Same = $true },
            @{ Location = '/repositories/1/actions/runs/2'; Same = $true })) {
        $next = [Uri]::new($apiUri, $case.Location)
        Assert ((Test-AclApiHost $next $apiUri) -eq $case.Same) "API host rule: $($case.Location)"
    }
    # The same kind of Location from a stub: never followed, the release stays unverified.
    $stub = Start-AclApiStub "http://127.0.0.1${tatweel}:{port}/repositories/1346243985/actions/runs/123" 1
    try {
        & { ${function:Invoke-AclGitHubApi} = $realApi
            function Get-AclApiBase { "http://127.0.0.1:$($stub.Port)" }
            $release = Get-AclRelease $git $temp $true 3>$null
            Assert ($release.Sha -eq $sha -and $release.Unverified) "A look-alike API host must stay unverified: $($release.Unverified)" }
    } finally { $seen = Stop-AclApiStub $stub }
    Assert ($seen.Count -eq 1) "the token must not follow a look-alike API host: $($seen -join ' / ')"

    # Nothing to verify with: warn falls back to the tag text, enforce refuses.
    $unverifiable = @(
        @{ Name = 'no token'; Token = ''; Api = { throw 'must not call the API without a token' }; Why = 'no GitHub credential' },
        @{ Name = '403'; Token = 't'; Api = { @{ Code = 403 } }; Why = 'HTTP 403' },
        @{ Name = 'offline'; Token = 't'; Api = { @{ Code = 0 } }; Why = 'unreachable' },
        @{ Name = '404, repo hidden'; Token = 't'; Api = { @{ Code = 404 } }; Why = 'HTTP 404' })
    foreach ($case in $unverifiable) {
        & { function Get-AclGitHubToken { $case.Token }
            function Invoke-AclGitHubApi { & $case.Api }
            $release = Get-AclRelease $git $temp $true 3>$null
            Assert ($release.Sha -eq $sha -and $release.Unverified -match $case.Why) "warn fallback failed: $($case.Name)"
            $env:ACL_UPDATE_GATE = 'enforce'
            try { Expect-Failure { Get-AclRelease $git $temp $true } $case.Why } finally { Remove-Item Env:ACL_UPDATE_GATE }
        }
    }

    # The fallback is still the old check: a tag that does not record success is refused.
    & $git -C $temp tag -d acl-release-test | Out-Null
    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-test -m 'Built https://github.com/MojoTheApe/adopy-campaing-launcher/actions/runs/123'
    & { function Get-AclGitHubToken { '' }
        Expect-Failure { Get-AclRelease $git $temp $true } 'does not record success' }
    & $git -C $temp tag -d acl-release-test | Out-Null
    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-test -m 'CI success https://github.com/MojoTheApe/adopy-campaing-launcher/actions/runs/123'

    # The token lookup runs git in the clone, with no prompt and no askpass.
    & {
        function Invoke-FakeGit {
            $script:gitArgs = $args
            $script:askpassSeen = "$env:GIT_ASKPASS|$env:SSH_ASKPASS|$env:GIT_TERMINAL_PROMPT|$env:GCM_INTERACTIVE"
            $global:LASTEXITCODE = 0
            'protocol=https'; 'host=github.com'; 'password=stored-token'
        }
        ${function:Get-AclGitHubToken} = $realTokenLookup
        $env:GIT_ASKPASS = 'C:\ide\askpass.exe'; $env:SSH_ASKPASS = 'C:\ssh\askpass.exe'
        $savedToken = $env:ACL_UPDATE_GATE_TOKEN; $env:ACL_UPDATE_GATE_TOKEN = $null
        try {
            $token = Get-AclGitHubToken 'Invoke-FakeGit' 'C:\acl-target'
            Assert ($token -eq 'stored-token') 'stored credential must be used'
            Assert (($script:gitArgs -join ' ') -eq '-C C:\acl-target -c core.askPass= credential fill') "git args: $($script:gitArgs -join ' ')"
            Assert ($script:askpassSeen -eq '||0|never') "askpass must be off during the lookup: $script:askpassSeen"
            Assert ($env:GIT_ASKPASS -eq 'C:\ide\askpass.exe' -and $env:SSH_ASKPASS -eq 'C:\ssh\askpass.exe') 'environment must be restored'
        } finally {
            Remove-Item Env:GIT_ASKPASS, Env:SSH_ASKPASS -ErrorAction SilentlyContinue
            $env:ACL_UPDATE_GATE_TOKEN = $savedToken
        }
    }

    # ACL-3176 (R1210A note): the stored credential is asked for every accepted name,
    # the current one first; the first non-empty answer wins.
    & {
        function Invoke-FakeGit {
            $query = @($input) -join "`n"
            $path = ([regex]::Match($query, '(?m)^path=(.+)$')).Groups[1].Value
            $script:pathsAsked += @($path)
            if ($script:throwFor -eq $path) { throw 'git credential crashed' }
            if ($script:answers.ContainsKey($path)) {
                $global:LASTEXITCODE = 0
                'protocol=https'; 'host=github.com'; "password=$($script:answers[$path])"
            } else { $global:LASTEXITCODE = 128 }
        }
        ${function:Get-AclGitHubToken} = $realTokenLookup
        $saved = @{}
        foreach ($name in @('ACL_UPDATE_GATE_TOKEN', 'GH_TOKEN', 'GITHUB_TOKEN')) {
            $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
            [Environment]::SetEnvironmentVariable($name, $null, 'Process')
        }
        try {
            $current = "$(Get-AclRepoName).git"; $previous = "$previousName.git"
            $script:answers = @{ $current = 'current-token'; $previous = 'previous-token' }
            $script:pathsAsked = @()
            Assert ((Get-AclGitHubToken 'Invoke-FakeGit' 'C:\acl-target') -eq 'current-token') 'current name first'
            Assert (($script:pathsAsked -join ',') -eq $current) "asked: $($script:pathsAsked -join ',')"
            $script:answers = @{ $previous = 'previous-token' }
            $script:pathsAsked = @()
            & { function Get-AclAcceptedRepos { @((Get-AclRepoName)) }
                Assert ((Get-AclGitHubToken 'Invoke-FakeGit' 'C:\acl-target') -eq '') 'a previous name is not asked before a rename'
                Assert (($script:pathsAsked -join ',') -eq $current) "asked: $($script:pathsAsked -join ',')" }
            & { function Get-AclAcceptedRepos { @((Get-AclRepoName), $previousName) }
                $script:pathsAsked = @()
                Assert ((Get-AclGitHubToken 'Invoke-FakeGit' 'C:\acl-target') -eq 'previous-token') 'previous-name credential must be used after a rename'
                Assert (($script:pathsAsked -join ',') -eq "$current,$previous") "asked: $($script:pathsAsked -join ',')"
                # An empty stored password for the current name is no answer.
                $script:answers = @{ $current = ''; $previous = 'previous-token' }
                Assert ((Get-AclGitHubToken 'Invoke-FakeGit' 'C:\acl-target') -eq 'previous-token') 'empty password must not stop the lookup'
                # A failing lookup for one name never hides the next one.
                $script:answers = @{ $previous = 'previous-token' }; $script:throwFor = $current
                try { Assert ((Get-AclGitHubToken 'Invoke-FakeGit' 'C:\acl-target' 3>$null) -eq 'previous-token') 'a failed lookup must not hide the next name' }
                finally { $script:throwFor = $null } }
        } finally {
            foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process') }
        }
    }

    # The token-lookup scenario above puts the real lookup back; the scenarios below
    # must not depend on a GitHub credential of the machine running them.
    function Get-AclGitHubToken { 'test-token' }

    # Main ahead of the last release: the tag's commit is installed, not main's tip.
    # Release order is by the tagged COMMIT's date, so give the commits distinct dates.
    $savedDate = $env:GIT_COMMITTER_DATE
    $env:GIT_COMMITTER_DATE = ([DateTime]::UtcNow.AddDays(1)).ToString('yyyy-MM-ddTHH:mm:ssZ')
    try { & $git -C $temp -c user.name=Test -c user.email=test@example.invalid commit --allow-empty --quiet -m 'main moved on' }
    finally { if ($null -eq $savedDate) { Remove-Item Env:GIT_COMMITTER_DATE -ErrorAction SilentlyContinue } else { $env:GIT_COMMITTER_DATE = $savedDate } }
    $mainSha = (& $git -C $temp rev-parse HEAD).Trim()
    & $git -C $temp update-ref refs/remotes/origin/main $mainSha
    Assert ($mainSha -ne $sha) 'fixture: main must be ahead of the release'
    & { function Invoke-AclGitHubApi { @{ Code = 200; Body = (New-FakeRun @{ head_sha = $sha }) } }
        $release = Get-AclRelease $git $temp $true
        Assert ($release.Sha -eq $sha) 'Release must be the tag commit, not main tip'
        Assert ($release.Tag -eq 'acl-release-test') 'Release must name the tag'
        # CI run of main's tip is not the tagged commit's run.
        & { function Invoke-AclGitHubApi { @{ Code = 200; Body = (New-FakeRun @{ head_sha = $mainSha }) } }
            Expect-Failure { Get-AclRelease $git $temp $true } 'tagged commit' }
        # Existing install sitting on the release commit has nothing to update: fine.
        & $git -C $temp -c user.name=Test -c user.email=test@example.invalid checkout --quiet --detach $sha
        $release = Get-AclRelease $git $temp $false
        Assert ($release.Sha -eq $sha) 'HEAD already on the release must be accepted'
        & $git -C $temp -c user.name=Test -c user.email=test@example.invalid checkout --quiet --detach $mainSha }

    # Two releases: the newer one is invalid (does not record success) -> older one wins.
    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-newer-bad $mainSha -m 'Built https://github.com/MojoTheApe/adopy-campaing-launcher/actions/runs/124'
    & { function Get-AclGitHubToken { '' }
        $release = Get-AclRelease $git $temp $true 3>$null
        Assert ($release.Tag -eq 'acl-release-test' -and $release.Sha -eq $sha) 'Invalid newer tag must fall through to the older valid one' }
    # Newer valid tag verified by the API wins over the older one.
    & $git -C $temp tag -d acl-release-newer-bad | Out-Null
    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-newer-good $mainSha -m 'CI success https://github.com/MojoTheApe/adopy-campaing-launcher/actions/runs/124'
    & { function Invoke-AclGitHubApi { @{ Code = 200; Body = (New-FakeRun @{ id = 124; head_sha = $mainSha }) } }
        $release = Get-AclRelease $git $temp $true
        Assert ($release.Tag -eq 'acl-release-newer-good' -and $release.Sha -eq $mainSha) 'Newest valid tag must win' }
    # An OLDER commit re-tagged LATER (newest tag object) must not beat a valid tag on a newer commit.
    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid tag -a acl-release-retagged-old $sha -m 'CI success https://github.com/MojoTheApe/adopy-campaing-launcher/actions/runs/125'
    & { function Invoke-AclGitHubApi([string]$Token, [string]$Path) {
            $id = [int]($Path -replace '.*/', '')
            @{ Code = 200; Body = (New-FakeRun @{ id = $id; head_sha = $(if ($id -eq 125) { $sha } else { $mainSha }) }) } }
        $release = Get-AclRelease $git $temp $true
        Assert ($release.Tag -eq 'acl-release-newer-good' -and $release.Sha -eq $mainSha) 'Re-tagging an old commit must not downgrade the install'
        # Newer tag's CI run rejected by the API -> the older verified tag is chosen.
        & { function Invoke-AclGitHubApi([string]$Token, [string]$Path) {
                $id = [int]($Path -replace '.*/', '')
                if ($id -eq 124) { @{ Code = 200; Body = (New-FakeRun @{ id = 124; head_sha = $mainSha; conclusion = 'failure' }) } }
                else { @{ Code = 200; Body = (New-FakeRun @{ id = $id; head_sha = $sha }) } } }
            $release = Get-AclRelease $git $temp $true
            Assert ($release.Tag -eq 'acl-release-retagged-old' -and $release.Sha -eq $sha) 'Rejected newer tag must fall through to the older verified one' } }
    & $git -C $temp tag -d acl-release-retagged-old | Out-Null
    & $git -C $temp tag -d acl-release-newer-good | Out-Null

    & $git -C $temp -c user.name=Test -c user.email=test@example.invalid commit --allow-empty --quiet -m divergence
    & { function Invoke-AclGitHubApi { @{ Code = 200; Body = (New-FakeRun @{}) } }
        Expect-Failure { Get-AclRelease $git $temp $false } 'Git failed' }
} finally { Remove-Item -LiteralPath $temp -Recurse -Force }
Write-Host 'Bootstrap scenarios passed'
