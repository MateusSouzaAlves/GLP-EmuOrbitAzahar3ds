[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string] $AzaharSource,
    [Parameter(Mandatory = $true)]
    [string] $NdkRoot,
    [Parameter(Mandatory = $true)]
    [string] $CMakeRoot,
    [Parameter(Mandatory = $true)]
    [string] $Ninja,
    [string] $BuildDirectory,
    [string] $OutputDirectory = (Join-Path $env:TEMP 'emuorbit-n3ds-reference-core'),
    [ValidateRange(1,64)][int] $BuildParallelism = 2,
    [switch] $UpdateCompatibilityCandidate,
    [switch] $PreviousDisplayBaseline,
    [switch] $PreviousPipelineBaseline,
    [switch] $PreviousDlpBaseline,
    [switch] $PreviousWorkerStopBaseline,
    [switch] $PreviousFenceWaitBaseline,
    [switch] $PreviousFenceLifetimeBaseline,
    [switch] $VulkanCacheRecoveryCandidate
)

$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$manifestPath = Join-Path $projectRoot 'config\nintendo3ds-source-scope.json'
$manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 |
    ConvertFrom-Json
$upstream = @($manifest.distributedUpstreams) |
    Where-Object { $_.id -eq 'azahar' } |
    Select-Object -First 1
if ($null -eq $upstream) {
    throw 'O manifesto não contém o upstream Azahar.'
}
$buildSpec = $manifest.referenceBuild
$sourceRoot = (Resolve-Path -LiteralPath $AzaharSource).Path
$ndkPath = (Resolve-Path -LiteralPath $NdkRoot).Path
$cmake = Join-Path (Resolve-Path -LiteralPath $CMakeRoot).Path 'bin\cmake.exe'
$ninjaPath = (Resolve-Path -LiteralPath $Ninja).Path
$expectedRevision = $upstream
if ($UpdateCompatibilityCandidate) {
    $expectedRevision = $manifest.n3ds09Decision.updateCompatibilityCandidate
    if ($null -eq $expectedRevision) {
        throw 'O manifesto não contém candidato de atualização do Azahar.'
    }
}
$expectedCommit = [string] $expectedRevision.commit
$expectedSubmoduleCount = [int] $expectedRevision.recursiveSubmoduleCount
$patches = @(
    (Join-Path $projectRoot `
        'nintendo3dscore\patches\azahar-build-worktree-hooks.patch'),
    (Join-Path $projectRoot `
        'nintendo3dscore\patches\azahar-2126.0-offline-no-legacy-tls.patch'),
    (Join-Path $projectRoot `
        'nintendo3dscore\patches\azahar-2126.0-libretro-software-android.patch'),
    (Join-Path $projectRoot `
        'nintendo3dscore\patches\azahar-2126.0-libretro-vfs-seek-semantics.patch')
)
$activeArtifact = $buildSpec
if (-not $UpdateCompatibilityCandidate -and $manifest.playQualityRecoveryCore) {
    $activeArtifact = $manifest.playQualityRecoveryCore
    if ($activeArtifact.status -ne 'PINNED_RELEASE_CANDIDATE' -or $activeArtifact.baseReference -ne 'referenceBuild' -or
        $activeArtifact.baselineStrippedSha256 -ne $buildSpec.strippedSha256 -or
        @($activeArtifact.patches).Count -ne 1 -or $activeArtifact.patches[0] -ne
            'nintendo3dscore/patches/azahar-2126.0-vulkan-zero-title-recovery.candidate.patch') {
        throw 'Unexpected recovery core recipe; never apply an arbitrary patch or relax a pin'
    }
    $patches += Join-Path $projectRoot $activeArtifact.patches[0]
}
# Historical baseline reconstruction remains explicit and pinned; normal builds use the display fix.
if ($UpdateCompatibilityCandidate -and $PreviousDisplayBaseline) {
    throw 'Choose one pinned reference recipe'
}
if (-not $UpdateCompatibilityCandidate -and -not $PreviousDisplayBaseline) {
    $displayArtifact = $manifest.vulkanDisplayRecoveryCore
    if ($null -eq $displayArtifact -or $displayArtifact.status -ne 'PINNED_RELEASE_CANDIDATE' -or
        $displayArtifact.baseReference -ne 'playQualityRecoveryCore' -or
        $displayArtifact.baselineStrippedSha256 -ne $activeArtifact.strippedSha256 -or
        @($displayArtifact.patches).Count -ne 1 -or $displayArtifact.patches[0] -ne
            'nintendo3dscore/patches/azahar-2126.0-vulkan-display-unavailable.patch') {
        throw 'Unexpected display recovery recipe; never apply an arbitrary patch or relax a pin'
    }
    $displayPatch = Join-Path $projectRoot $displayArtifact.patches[0]
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $displayPatch).Hash.ToLowerInvariant() -ne
            $displayArtifact.patchSha256) {
        throw 'Display recovery patch differs from its exact source pin'
    }
    $patches += $displayPatch
    $activeArtifact = $displayArtifact
}
# The pipeline fix is the normal recipe; -PreviousPipelineBaseline rebuilds the exact display pin.
if ($PreviousPipelineBaseline -and ($UpdateCompatibilityCandidate -or $PreviousDisplayBaseline)) {
    throw 'Choose one pinned reference recipe'
}
if (-not $UpdateCompatibilityCandidate -and -not $PreviousDisplayBaseline -and -not $PreviousPipelineBaseline) {
    $pipelineArtifact = $manifest.vulkanPipelineRecoveryCore
    if ($null -eq $pipelineArtifact -or $pipelineArtifact.status -ne 'PINNED_RELEASE_CANDIDATE' -or
        $pipelineArtifact.baseReference -ne 'vulkanDisplayRecoveryCore' -or
        $pipelineArtifact.baselineStrippedSha256 -ne $activeArtifact.strippedSha256 -or
        @($pipelineArtifact.patches).Count -ne 1 -or $pipelineArtifact.patches[0] -ne
            'nintendo3dscore/patches/azahar-2126.0-vulkan-pipeline-unavailable.patch') {
        throw 'Unexpected pipeline recovery recipe; never apply an arbitrary patch or relax a pin'
    }
    $pipelinePatch = Join-Path $projectRoot $pipelineArtifact.patches[0]
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $pipelinePatch).Hash.ToLowerInvariant() -ne
            $pipelineArtifact.patchSha256) {
        throw 'Pipeline recovery patch differs from its exact source pin'
    }
    $patches += $pipelinePatch
    $activeArtifact = $pipelineArtifact
}
# The DLP shutdown fix is the normal recipe; -PreviousDlpBaseline rebuilds the exact pipeline pin.
if ($PreviousDlpBaseline -and ($UpdateCompatibilityCandidate -or $PreviousDisplayBaseline -or $PreviousPipelineBaseline)) {
    throw 'Choose one pinned reference recipe'
}
if (-not $UpdateCompatibilityCandidate -and -not $PreviousDisplayBaseline -and -not $PreviousPipelineBaseline -and
        -not $PreviousDlpBaseline) {
    $dlpArtifact = $manifest.dlpShutdownRecoveryCore
    if ($null -eq $dlpArtifact -or $dlpArtifact.status -ne 'PINNED_RELEASE_CANDIDATE' -or
        $dlpArtifact.baseReference -ne 'vulkanPipelineRecoveryCore' -or
        $dlpArtifact.baselineStrippedSha256 -ne $activeArtifact.strippedSha256 -or
        @($dlpArtifact.patches).Count -ne 1 -or $dlpArtifact.patches[0] -ne
            'nintendo3dscore/patches/azahar-2126.0-dlp-shutdown-workers.patch') {
        throw 'Unexpected DLP shutdown recipe; never apply an arbitrary patch or relax a pin'
    }
    $dlpPatch = Join-Path $projectRoot $dlpArtifact.patches[0]
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $dlpPatch).Hash.ToLowerInvariant() -ne
            $dlpArtifact.patchSha256) {
        throw 'DLP shutdown patch differs from its exact source pin'
    }
    $patches += $dlpPatch
    $activeArtifact = $dlpArtifact
}
# The worker-stop fix is the normal recipe; -PreviousWorkerStopBaseline rebuilds the exact DLP pin.
if ($PreviousWorkerStopBaseline -and ($UpdateCompatibilityCandidate -or $PreviousDisplayBaseline -or
        $PreviousPipelineBaseline -or $PreviousDlpBaseline)) {
    throw 'Choose one pinned reference recipe'
}
if (-not $UpdateCompatibilityCandidate -and -not $PreviousDisplayBaseline -and -not $PreviousPipelineBaseline -and
        -not $PreviousDlpBaseline -and -not $PreviousWorkerStopBaseline) {
    $workerArtifact = $manifest.workerStopRecoveryCore
    if ($null -eq $workerArtifact -or $workerArtifact.status -ne 'PINNED_RELEASE_CANDIDATE' -or
        $workerArtifact.baseReference -ne 'dlpShutdownRecoveryCore' -or
        $workerArtifact.baselineStrippedSha256 -ne $activeArtifact.strippedSha256 -or
        @($workerArtifact.patches).Count -ne 1 -or $workerArtifact.patches[0] -ne
            'nintendo3dscore/patches/azahar-2126.0-worker-stop-wakeup.patch') {
        throw 'Unexpected worker-stop recipe; never apply an arbitrary patch or relax a pin'
    }
    $workerPatch = Join-Path $projectRoot $workerArtifact.patches[0]
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $workerPatch).Hash.ToLowerInvariant() -ne
            $workerArtifact.patchSha256) {
        throw 'Worker-stop patch differs from its exact source pin'
    }
    $patches += $workerPatch
    $activeArtifact = $workerArtifact
}
# The fence-wait fix is the normal recipe; -PreviousFenceWaitBaseline rebuilds the exact worker-stop pin.
if ($PreviousFenceWaitBaseline -and ($UpdateCompatibilityCandidate -or $PreviousDisplayBaseline -or
        $PreviousPipelineBaseline -or $PreviousDlpBaseline -or $PreviousWorkerStopBaseline)) {
    throw 'Choose one pinned reference recipe'
}
if (-not $UpdateCompatibilityCandidate -and -not $PreviousDisplayBaseline -and -not $PreviousPipelineBaseline -and
        -not $PreviousDlpBaseline -and -not $PreviousWorkerStopBaseline -and -not $PreviousFenceWaitBaseline) {
    $fenceArtifact = $manifest.vulkanFenceWaitRecoveryCore
    if ($null -eq $fenceArtifact -or $fenceArtifact.status -ne 'PINNED_RELEASE_CANDIDATE' -or
        $fenceArtifact.baseReference -ne 'workerStopRecoveryCore' -or
        $fenceArtifact.baselineStrippedSha256 -ne $activeArtifact.strippedSha256 -or
        @($fenceArtifact.patches).Count -ne 1 -or $fenceArtifact.patches[0] -ne
            'nintendo3dscore/patches/azahar-2126.0-vulkan-fence-wait-recovery.patch') {
        throw 'Unexpected fence-wait recipe; never apply an arbitrary patch or relax a pin'
    }
    $fencePatch = Join-Path $projectRoot $fenceArtifact.patches[0]
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $fencePatch).Hash.ToLowerInvariant() -ne
            $fenceArtifact.patchSha256) {
        throw 'Fence-wait patch differs from its exact source pin'
    }
    $patches += $fencePatch
    $activeArtifact = $fenceArtifact
}
# Reproduce the previous distributed core explicitly, with its recipe intact.
if ($PreviousFenceLifetimeBaseline -and ($UpdateCompatibilityCandidate -or $PreviousDisplayBaseline -or
        $PreviousPipelineBaseline -or $PreviousDlpBaseline -or $PreviousWorkerStopBaseline -or
        $PreviousFenceWaitBaseline)) {
    throw 'Choose one pinned reference recipe'
}
if (-not $UpdateCompatibilityCandidate -and -not $PreviousDisplayBaseline -and -not $PreviousPipelineBaseline -and
        -not $PreviousDlpBaseline -and -not $PreviousWorkerStopBaseline -and -not $PreviousFenceWaitBaseline -and
        -not $PreviousFenceLifetimeBaseline) {
    $lifetimeArtifact = $manifest.vulkanFenceLifetimeCore
    if ($null -eq $lifetimeArtifact -or $lifetimeArtifact.status -ne 'PINNED_RELEASE_CANDIDATE' -or
        $lifetimeArtifact.baseReference -ne 'vulkanFenceWaitRecoveryCore' -or
        $lifetimeArtifact.baselineStrippedSha256 -ne $activeArtifact.strippedSha256 -or
        @($lifetimeArtifact.patches).Count -ne 1 -or $lifetimeArtifact.patches[0] -ne
            'nintendo3dscore/patches/azahar-2126.0-vulkan-fence-lifetime.patch') {
        throw 'Unexpected fence lifetime recipe; never apply an arbitrary patch or relax a pin'
    }
    $lifetimePatch = Join-Path $projectRoot $lifetimeArtifact.patches[0]
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $lifetimePatch).Hash.ToLowerInvariant() -ne
            $lifetimeArtifact.patchSha256) {
        throw 'Fence lifetime patch differs from its exact source pin'
    }
    $patches += $lifetimePatch
    $activeArtifact = $lifetimeArtifact
}
if ($VulkanCacheRecoveryCandidate) {
    $cacheArtifact = $manifest.vulkanShaderCacheRecoveryCandidate
    if ($null -eq $cacheArtifact -or $cacheArtifact.status -ne 'LOCAL_VALIDATION_CANDIDATE' -or
        $cacheArtifact.baseReference -ne 'vulkanFenceLifetimeCore' -or
        $activeArtifact.strippedSha256 -ne $manifest.vulkanFenceLifetimeCore.strippedSha256 -or
        @($cacheArtifact.patches).Count -ne 1 -or $cacheArtifact.patches[0] -ne
            'nintendo3dscore/patches/azahar-2126.0-vulkan-cache-recovery.patch') {
        throw 'A recuperação de cache exige a referência Vulkan atual e seu patch fixado.'
    }
    $cachePatch = Join-Path $projectRoot $cacheArtifact.patches[0]
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $cachePatch).Hash.ToLowerInvariant() -ne
        $cacheArtifact.patchSha256) {
        throw 'O patch de recuperação de cache diverge do SHA-256 fixado.'
    }
    $patches += $cachePatch
    $activeArtifact = $cacheArtifact
    if (-not $PSBoundParameters.ContainsKey('OutputDirectory')) {
        $OutputDirectory = Join-Path $env:TEMP 'emuorbit-n3ds-vulkan-cache-recovery-candidate'
    }
}
$hardeningScript = (Resolve-Path -LiteralPath (Join-Path $projectRoot `
    'nintendo3dscore\src\main\cpp\azahar_hardening.cmake')).Path.Replace('\', '/')
$coreExportMap = (Resolve-Path -LiteralPath (Join-Path $projectRoot `
    'nintendo3dscore\src\main\cpp\azahar_libretro.exports.map')).Path.Replace('\', '/')

function Test-GitPatch {
    param(
        [Parameter(Mandatory = $true)]
        [string] $Repository,
        [Parameter(Mandatory = $true)]
        [string] $Patch,
        [switch] $Reverse
    )

    $arguments = @('-C', $Repository, 'apply')
    if ($Reverse) {
        $arguments += '--reverse'
    }
    $arguments += @('--check', $Patch)
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'SilentlyContinue'
        & git @arguments 2>$null
        return $LASTEXITCODE -eq 0
    } finally {
        $ErrorActionPreference = $previousPreference
    }
}

if (-not $BuildDirectory) {
    $BuildDirectory = Join-Path $sourceRoot 'build\emuorbit-android-arm64-v8a'
}

$ndkProperties = Get-Content -LiteralPath (Join-Path $ndkPath 'source.properties') `
    -Raw -Encoding UTF8
if ($ndkProperties -notmatch "(?m)^Pkg\.Revision\s*=\s*$([regex]::Escape([string] $buildSpec.androidNdk))\s*$") {
    throw "Android NDK divergente; esperado $($buildSpec.androidNdk)."
}
$cmakeVersionOutput = @(& $cmake --version)
$cmakeVersionExitCode = $LASTEXITCODE
$cmakeVersionLine = $cmakeVersionOutput | Select-Object -First 1
if ($cmakeVersionExitCode -ne 0 -or
        $cmakeVersionLine -ne "cmake version $($buildSpec.cmake)") {
    throw "CMake divergente; esperado $($buildSpec.cmake)."
}
$ninjaVersion = (& $ninjaPath --version).Trim()
if ($LASTEXITCODE -ne 0 -or $ninjaVersion -ne [string] $buildSpec.ninja) {
    throw "Ninja divergente; esperado $($buildSpec.ninja)."
}

$actualCommit = (& git -C $sourceRoot rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or $actualCommit -ne $expectedCommit) {
    throw "Checkout Azahar inesperado: $actualCommit"
}
$shallowRepository = (& git -C $sourceRoot rev-parse --is-shallow-repository).Trim()
if ($LASTEXITCODE -ne 0 -or $shallowRepository -ne 'false') {
    throw 'A reprodução exige histórico Git completo; use acquire-nintendo3ds-source.ps1, não um clone raso.'
}
$sourceDateEpoch = (& git -C $sourceRoot show -s --format=%ct $expectedCommit).Trim()
if ($LASTEXITCODE -ne 0 -or $sourceDateEpoch -notmatch '^[0-9]+$') {
    throw 'Não foi possível fixar SOURCE_DATE_EPOCH pelo commit do Azahar.'
}
$submoduleStatus = & git -C $sourceRoot submodule status --recursive
if ($LASTEXITCODE -ne 0 -or @($submoduleStatus).Count -ne $expectedSubmoduleCount -or
        @($submoduleStatus | Where-Object { $_ -notmatch '^ [0-9a-f]{40} ' }).Count -ne 0) {
    throw "Os $expectedSubmoduleCount submódulos fixados do Azahar não estão inicializados e limpos."
}

foreach ($patch in $patches) {
    if (Test-GitPatch -Repository $sourceRoot -Patch $patch) {
        & git -C $sourceRoot apply $patch
        if ($LASTEXITCODE -ne 0) {
            exit $LASTEXITCODE
        }
    } elseif (-not (Test-GitPatch -Repository $sourceRoot -Patch $patch -Reverse)) {
        throw "Patch não corresponde ao checkout Azahar fixado: $patch"
    }
}

$toolchain = Join-Path $ndkPath 'build\cmake\android.toolchain.cmake'
$configureArguments = @(
    '-S', $sourceRoot,
    '-B', $BuildDirectory,
    '-G', 'Ninja',
    '-DCMAKE_BUILD_TYPE=Release',
    '-DENABLE_LIBRETRO=ON',
    '-DENABLE_SOFTWARE_RENDERER=ON',
    '-DENABLE_WEB_SERVICE=OFF',
    '-DENABLE_HTTPS=OFF',
    '-DANDROID_ABI=arm64-v8a',
    '-DANDROID_PLATFORM=android-21',
    '-DANDROID_STL=c++_static',
    "-DCMAKE_TOOLCHAIN_FILE=$toolchain",
    "-DCMAKE_MAKE_PROGRAM=$ninjaPath",
    "-DCMAKE_PROJECT_INCLUDE=$hardeningScript",
    "-DEMUORBIT_N3DS_CORE_EXPORT_MAP=$coreExportMap"
)
if (-not $UpdateCompatibilityCandidate -and -not $PreviousDisplayBaseline) {
    $configureArguments += '-DEMUORBIT_N3DS_NORMALIZE_DEBUG_PATHS=ON'
} else {
    $configureArguments += '-DEMUORBIT_N3DS_NORMALIZE_DEBUG_PATHS=OFF'
}
if (Test-Path Env:SOURCE_DATE_EPOCH) {
    $previousSourceDateEpoch = $env:SOURCE_DATE_EPOCH
}
$env:SOURCE_DATE_EPOCH = $sourceDateEpoch
$python = (Get-Command python -ErrorAction Stop).Source
try {
    & $python (Join-Path $PSScriptRoot 'generate-nintendo3ds-compliance.py') --check
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
    & $cmake @configureArguments
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
    $auditArguments = @(
        (Join-Path $PSScriptRoot 'audit-nintendo3ds-upstream.py'),
        '--source-root', $sourceRoot,
        '--build-root', $BuildDirectory,
        '--ninja', $ninjaPath
    )
    if ($UpdateCompatibilityCandidate) {
        $auditArguments += '--candidate'
    }
    & $python @auditArguments
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
    & $cmake --build $BuildDirectory --target azahar_libretro --parallel $BuildParallelism
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
} finally {
    if ($null -ne $previousSourceDateEpoch) {
        $env:SOURCE_DATE_EPOCH = $previousSourceDateEpoch
    } else {
        Remove-Item Env:SOURCE_DATE_EPOCH -ErrorAction SilentlyContinue
    }
}

$core = Join-Path $BuildDirectory 'bin\Release\azahar_libretro.so'
$llvmBin = Join-Path $ndkPath 'toolchains\llvm\prebuilt\windows-x86_64\bin'
$readelf = Join-Path $llvmBin 'llvm-readelf.exe'
$strip = Join-Path $llvmBin 'llvm-strip.exe'
$programHeaders = (& $readelf -lW $core) -join "`n"
if ($LASTEXITCODE -ne 0 -or $programHeaders -notmatch 'LOAD\s+.*0x4000') {
    throw 'O core Azahar não possui alinhamento ELF de 16 KiB.'
}
$linkCommand = (& $ninjaPath -C $BuildDirectory -t commands azahar_libretro |
        Select-Object -Last 1)
if ($linkCommand -match 'libressl|libssl\.a|libcrypto\.a') {
    throw 'A baseline offline ainda contém a implementação TLS incompatível.'
}

New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
$strippedCore = Join-Path $OutputDirectory 'azahar_libretro.so'
Copy-Item -LiteralPath $core -Destination $strippedCore -Force
& $strip --strip-all --remove-section=.comment $strippedCore
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
$actualSize = (Get-Item -LiteralPath $strippedCore).Length
$actualSha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $strippedCore).Hash.ToLowerInvariant()
if ($UpdateCompatibilityCandidate) {
    if ($actualSize -lt 1MB) {
        throw 'O candidato de atualização produziu um core inesperadamente pequeno.'
    }
    if ($expectedRevision.strippedBytes -and
            ($actualSize -ne [long] $expectedRevision.strippedBytes -or
            $actualSha256 -ne [string] $expectedRevision.strippedSha256)) {
        throw 'O candidato reproduzido diverge do tamanho ou SHA-256 fixado.'
    }
} elseif ($actualSize -ne [long] $activeArtifact.strippedBytes -or
        $actualSha256 -ne [string] $activeArtifact.strippedSha256) {
    throw 'O core reproduzido diverge do tamanho ou SHA-256 fixado no manifesto.'
}

Write-Host "N3DS_CORE=$strippedCore"
Write-Host "N3DS_CORE_REVISION=$expectedCommit"
Write-Host "N3DS_CORE_SIZE=$actualSize"
Write-Host "N3DS_CORE_SHA256=$actualSha256"
