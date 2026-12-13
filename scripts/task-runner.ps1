param(
    [switch]$Once,
    [string]$BlogPublishRoot
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)

function Invoke-Docker([string[]]$DockerArgs) {
    & docker @DockerArgs | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "docker $($DockerArgs[0]) exited with code $LASTEXITCODE."
    }
}

$project = docker compose config --format json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw 'Could not read Docker Compose configuration.' }
$binding = docker compose port app 8000
if ($LASTEXITCODE -ne 0 -or $binding -notmatch '^127\.0\.0\.1:[0-9]+$') {
    throw 'Start the Crocuta API with docker compose up first.'
}
$api = "http://$binding"
$network = "$($project.name)_default"
$state = (New-Item -ItemType Directory -Path '.demo' -Force).FullName
$workRoot = (New-Item -ItemType Directory -Path (Join-Path $state 'task-work') -Force).FullName
$outputRoot = (New-Item -ItemType Directory -Path (Join-Path $state 'builds') -Force).FullName
$lock = [IO.File]::Open((Join-Path $state 'task-runner.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
$runnerToken = $env:CROCUTA_RUNNER_TOKEN
if (!$runnerToken) { throw 'Set CROCUTA_RUNNER_TOKEN to an authorized runner application credential.' }

function Invoke-RunnerRequest([string]$Path, [string]$Body, [string]$Method = 'Post') {
    for ($attempt = 0; $attempt -lt 2; $attempt++) {
        $parameters = @{
            Uri = "$api$Path"
            Method = $Method
            Headers = @{ Authorization = "Bearer $script:runnerToken" }
            TimeoutSec = 8
            SkipHttpErrorCheck = $true
        }
        if ($Body) {
            $parameters.Body = $Body
            $parameters.ContentType = 'application/json'
        }
        $response = Invoke-WebRequest @parameters
        if ($response.StatusCode -ne 401) { return $response }
        $script:runnerToken = $env:CROCUTA_RUNNER_TOKEN
    }
    throw 'Task runner authorization failed.'
}

function Invoke-DockerPayload([guid]$Id, [string]$Context, [string]$Artifact, [string]$Zip) {
    if (!(Test-Path -LiteralPath (Join-Path $Context 'Dockerfile') -PathType Leaf)) {
        throw 'A dockerfile task requires a Dockerfile at the root of its payload.'
    }

    $hash = (Get-FileHash -LiteralPath $Zip).Hash.ToLowerInvariant()
    $image = "crocuta-task:$hash"
    docker image inspect --format '{{.Id}}' $image 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Invoke-Docker @('build', '--tag', $image, $Context)
    }

    $container = "crocuta-task-$Id"
    $dockerArgs = @(
        'create', '--name', $container, '--network', $network,
        '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
        '--env', 'CROCUTA_API_URL=http://app:8000', '--env', 'TASK_OUTPUT_DIR=/output',
        '--env', "CROCUTA_API_TOKEN=$env:CROCUTA_TASK_API_TOKEN",
        $image
    )
    Invoke-Docker $dockerArgs
    try {
        Write-Host "Starting dockerfile task $Id."
        Invoke-Docker @('start', '--attach', $container)
        $exitCode = docker inspect --format '{{.State.ExitCode}}' $container
        if ($LASTEXITCODE -ne 0 -or $exitCode -ne '0') { throw "Task container exited with code $exitCode." }
        Invoke-Docker @('cp', "${container}:/output/.", $Artifact)
    } finally {
        try { Invoke-Docker @('rm', '--force', '--volumes', $container) }
        catch { Write-Warning $_.Exception.Message }
    }
}

function Invoke-CommandPayload([string]$Context, [string]$Artifact, [string[]]$Entrypoint) {
    $program = $Entrypoint[0]
    if ([IO.Path]::IsPathRooted($program) -or [IO.Path]::GetFileName($program) -ne $program) {
        $program = [IO.Path]::GetFullPath($program, $Context)
    } else {
        $program = (Get-Command -Name $program -CommandType Application | Select-Object -First 1).Source
    }

    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $program
    $start.WorkingDirectory = $Context
    $start.UseShellExecute = $false
    $start.Environment['CROCUTA_API_URL'] = $api
    $start.Environment['CROCUTA_API_TOKEN'] = $env:CROCUTA_TASK_API_TOKEN
    $start.Environment['TASK_OUTPUT_DIR'] = $Artifact
    foreach ($argument in ($Entrypoint | Select-Object -Skip 1)) {
        $start.ArgumentList.Add($argument)
    }
    $process = [Diagnostics.Process]::Start($start)
    try {
        $process.WaitForExit()
        if ($process.ExitCode -ne 0) { throw "Task command exited with code $($process.ExitCode)." }
    } finally {
        $process.Dispose()
    }
}

function Invoke-TaskPayload([guid]$Id, [byte[]]$Payload, [string]$Type, [string[]]$Entrypoint) {
    $work = (New-Item -ItemType Directory -Path (Join-Path $workRoot "$Id")).FullName
    try {
        $zip = Join-Path $work 'payload.zip'
        $context = Join-Path $work 'context'
        New-Item -ItemType Directory -Path $context | Out-Null
        [IO.File]::WriteAllBytes($zip, $Payload)
        Expand-Archive -LiteralPath $zip -DestinationPath $context

        $artifact = Join-Path $work 'artifact'
        New-Item -ItemType Directory -Path $artifact | Out-Null
        switch ($Type) {
            'dockerfile' { Invoke-DockerPayload $Id $context $artifact $zip }
            'command' { Invoke-CommandPayload $context $artifact $Entrypoint }
            default { throw "Unsupported task type: $Type." }
        }

        $final = Join-Path $outputRoot "$Id"
        if (Test-Path -LiteralPath $final) { throw "Output for task $Id already exists." }
        [IO.Directory]::Move($artifact, $final)
        return ".demo/builds/$Id"
    } finally {
        $resolved = (Resolve-Path -LiteralPath $work).Path
        $prefix = $workRoot + [IO.Path]::DirectorySeparatorChar
        if ($resolved.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -and
            (Split-Path -Leaf $resolved) -eq "$Id") {
            Remove-Item -LiteralPath $resolved -Recurse -Force -ErrorAction Continue
        }
    }
}

try {
    Write-Host "Crocuta task runner listening for jobs from $api."
    while ($true) {
        try {
            $claim = Invoke-RunnerRequest '/_runner/claim'
            if ($claim.StatusCode -eq 204) {
                if ($Once) { break }
                Start-Sleep -Seconds 2
                continue
            }
            if ($claim.StatusCode -ne 200) { throw "Claim returned HTTP $($claim.StatusCode)." }
            $id = [guid]::Parse(@($claim.Headers['X-Task-Run-Id'])[0])
            try {
                $type = @($claim.Headers['X-Task-Type'])[0]
                $entrypoint = @()
                if ($type -eq 'command') {
                    $encodedEntrypoint = @($claim.Headers['X-Task-Entrypoint'])[0]
                    $entrypoint = ConvertFrom-Json -InputObject $encodedEntrypoint -NoEnumerate
                    if ($entrypoint -isnot [array] -or !$entrypoint.Count -or
                        [string]::IsNullOrWhiteSpace($entrypoint[0])) {
                        throw 'The task entrypoint must be a nonempty argument array.'
                    }
                    foreach ($argument in $entrypoint) {
                        if ($argument -isnot [string]) { throw 'Task entrypoint arguments must be strings.' }
                    }
                }
                $publish = $false
                if ($BlogPublishRoot) {
                    $run = Invoke-RunnerRequest -Path "/task-runs/$id" -Method Get
                    if ($run.StatusCode -ne 200) {
                        throw "Could not identify task $id for publishing (HTTP $($run.StatusCode))."
                    }
                    $publish = ($run.Content | ConvertFrom-Json).task_key -eq 'blog-build'
                }
                $artifact = Invoke-TaskPayload $id ($claim.RawContentStream.ToArray()) $type $entrypoint
                if ($publish) {
                    & python3 (Join-Path $PSScriptRoot 'publish-blog.py') $BlogPublishRoot (Join-Path $artifact 'dist') "$id"
                    if ($LASTEXITCODE -ne 0) { throw "Could not publish the blog for task $id. See the runner log." }
                }
                $result = @{ artifact = $artifact }
            } catch {
                $result = @{ error = $_.Exception.Message }
            }
            $finish = Invoke-RunnerRequest "/_runner/runs/$id/finish" ($result | ConvertTo-Json -Compress)
            if ($finish.StatusCode -ne 204) { throw "Completion returned HTTP $($finish.StatusCode)." }
            Write-Host "Task $id finished." ($result | ConvertTo-Json -Compress)
            if ($Once) { break }
        } catch {
            Write-Warning $_.Exception.Message
            if ($Once) { throw }
            Start-Sleep -Seconds 2
        }
    }
} finally {
    $lock.Dispose()
}
