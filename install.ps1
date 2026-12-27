# Public Windows installer. Run the command from the dualroute-install README in PowerShell.
& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    $version = '3.14.11'
    $sshVersion = '10.4.0.0p1-Preview'
    $platforms = @{
        AMD64 = @('amd64', '52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964',
            'Win64', 'b67ff8becd203502190ec42ac7787c24c2cd3325ed7700485fe7a1c83d2a7957')
        ARM64 = @('arm64', 'e3468b4af2bec7dd6390a271f347213b1a18658b0bf33a9d2b73554a2fba536e',
            'ARM64', 'd2b1928225479fec9e0c938f527fdb5ed676446cca1bbcc5af84aca1f272842e')
        x86 = @('win32', 'f1543601436a99754e06c366269424551fe78fd204a17d08b159ff6e64ac0128',
            'Win32', '4f7218ec8f1df9217ed17fbfaf16057d7d40559a04eeae710ce234feabbd618b')
    }
    $arch = $env:PROCESSOR_ARCHITEW6432
    if (-not $arch) { $arch = $env:PROCESSOR_ARCHITECTURE }
    $platform = $platforms[$arch]
    if (-not $platform) { throw 'This installer requires Windows on x64, ARM64 or x86.' }
    Add-Type -AssemblyName System.IO.Compression.FileSystem

    function Expand-VerifiedZip($url, $digest, $archive, $destination) {
        Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $archive -TimeoutSec 120
        $hash = [Security.Cryptography.SHA256]::Create()
        $stream = [IO.File]::OpenRead($archive)
        try {
            $actual = [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-', '')
        } finally {
            $stream.Dispose()
            $hash.Dispose()
        }
        if ($actual -ne $digest) {
            throw "Download checksum did not match for $url"
        }
        [IO.Compression.ZipFile]::ExtractToDirectory($archive, $destination)
    }

    $tempRoot = (Resolve-Path -LiteralPath ([IO.Path]::GetTempPath())).Path
    $runId = [Guid]::NewGuid().ToString('N')
    $work = [IO.Directory]::CreateDirectory((Join-Path $tempRoot "dualroute-installer-$runId")).FullName
    $kit = Join-Path (Join-Path $HOME 'DualRoute') "kit-$(Get-Date -Format yyyyMMdd-HHmmss)-$($runId.Substring(0, 8))"
    $originalPath = $env:Path
    try {
        Write-Host 'Downloading the DualRoute installer and portable Python...'
        $bundle = Join-Path $work 'installer.zip'
        Invoke-WebRequest -UseBasicParsing -Uri 'https://codeload.github.com/LEH1CH/dualroute-install/zip/refs/heads/main' `
            -OutFile $bundle -TimeoutSec 120
        [IO.Compression.ZipFile]::ExtractToDirectory($bundle, (Join-Path $work 'bundle'))
        $pythonDir = Join-Path $work 'python'
        Expand-VerifiedZip "https://www.python.org/ftp/python/$version/python-$version-embed-$($platform[0]).zip" `
            $platform[1] (Join-Path $work 'python.zip') $pythonDir

        if (-not (Get-Command ssh.exe -CommandType Application -ErrorAction SilentlyContinue)) {
            Write-Host 'Downloading the portable OpenSSH client...'
            $sshDir = Join-Path $work 'ssh'
            Expand-VerifiedZip "https://github.com/PowerShell/Win32-OpenSSH/releases/download/$sshVersion/OpenSSH-$($platform[2]).zip" `
                $platform[3] (Join-Path $work 'ssh.zip') $sshDir
            $sshExe = Get-ChildItem -LiteralPath $sshDir -Recurse -Filter ssh.exe -File | Select-Object -First 1
            if (-not $sshExe) { throw 'The downloaded OpenSSH client was not found.' }
            $env:Path = "$($sshExe.DirectoryName);$originalPath"
        }

        $router = Join-Path $work 'bundle\dualroute-install-main\tools\router\router.py'
        & (Join-Path $pythonDir 'python.exe') $router setup --kit $kit
        if ($LASTEXITCODE -ne 0) { throw "DualRoute setup exited with code $LASTEXITCODE. Kit: $kit" }
    } finally {
        $env:Path = $originalPath
        if ((Split-Path -Parent $work) -eq $tempRoot.TrimEnd('\') -and (Split-Path -Leaf $work) -eq "dualroute-installer-$runId") {
            Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}
