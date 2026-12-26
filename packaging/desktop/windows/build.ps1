#requires -Version 7.4
# Run on a clean Windows x64 builder. The smoke test installs and removes
# this edition under the build account. Signing requires a preinstalled
# certificate in that account's Personal store and signtool.exe on PATH.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Payload,
    [Parameter(Mandatory)][string]$Output,
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_.+-]*$')][string]$Stem,
    [Parameter(Mandatory)][ValidateSet('main', 'python')][string]$Edition,
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_.+-]*$')][string]$Version,
    [ValidatePattern('^[0-9a-fA-F]{40}$')][string]$SigningThumbprint
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
if (-not $IsWindows -or -not [Environment]::Is64BitProcess) {
    throw 'Run the Windows installer build in 64-bit PowerShell on Windows.'
}

function Invoke-CheckedProcess([string]$File, [string[]]$Arguments) {
    $process = Start-Process -FilePath $File -ArgumentList $Arguments -Wait -PassThru
    if ($process.ExitCode -ne 0) {
        throw "$File exited with code $($process.ExitCode)."
    }
}

function Assert-Signature([string]$File) {
    if ($SigningThumbprint) {
        $check = Get-AuthenticodeSignature -LiteralPath $File
        if ($check.Status -ne 'Valid' -or $check.SignerCertificate.Thumbprint -ne $SigningThumbprint) {
            throw "Invalid Authenticode signature for $File."
        }
    }
}

$Payload = (Resolve-Path -LiteralPath $Payload).Path
$Output = [IO.Directory]::CreateDirectory($Output).FullName
foreach ($file in 'manifest.json', 'python\python.exe', 'python\pythonw.exe', 'launch.py') {
    if (-not (Test-Path -LiteralPath (Join-Path $Payload $file) -PathType Leaf)) {
        throw "Missing required bundle file $file."
    }
}
$manifest = Get-Content -Raw -LiteralPath "$Payload\manifest.json" | ConvertFrom-Json
if ($manifest.edition -ne $Edition -or $manifest.version -ne $Version) {
    throw 'The package edition and version must match the bundled manifest.'
}

$label = if ($Edition -eq 'main') { 'ChemRefine' } else { 'ChemRefine Python' }
$generation = 'app-' + (Get-FileHash -LiteralPath "$Payload\manifest.json").Hash.Substring(0, 16)
$registration = "ChemRefine.Desktop.$Edition"
$registrationPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\${registration}_is1"
$shortcut = Join-Path ([Environment]::GetFolderPath('Programs')) "$label.lnk"
if ((Test-Path -LiteralPath $registrationPath) -or (Test-Path -LiteralPath $shortcut)) {
    throw "Use a clean build account. $label is already installed."
}
$iscc = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'
if (-not (Test-Path -LiteralPath $iscc)) {
    $iscc = (Get-Command ISCC.exe -CommandType Application).Source
}
$compiler = "$env:SystemRoot\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$private = [Environment]::GetFolderPath('LocalApplicationData')
$work = [IO.Directory]::CreateDirectory((Join-Path $private ("cr-" + [guid]::NewGuid()))).FullName
$install = Join-Path $work 'H₂O study'
$runtime = Join-Path $install $generation
$launcher = Join-Path $install 'ChemRefine.exe'
$cli = Join-Path $install 'ChemRefine-CLI.exe'
$installer = Join-Path $work "$Stem.exe"
$uninstall = Join-Path $install 'unins000.exe'
$quiet = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART')
try {
    $icon = "$PSScriptRoot\..\..\..\src\chemrefine\gui\static\brand\icon-512.png"
    & magick.exe $icon -define 'icon:auto-resize=256,128,64,48,32,16' "$work\ChemRefine.ico"
    $source = 'internal static class Bundle { public const string Directory = "' + $generation + '"; }'
    Set-Content -LiteralPath "$work\Bundle.cs" -Value $source -Encoding ascii
    $common = @('/nologo', '/platform:x64', '/optimize+', "/win32icon:$work\ChemRefine.ico",
                "$work\Bundle.cs", "$PSScriptRoot\ChemRefine.cs")
    & $compiler /target:winexe /reference:System.Windows.Forms.dll "/out:$work\ChemRefine.exe" @common
    & $compiler /target:exe /define:CLI "/out:$work\ChemRefine-CLI.exe" @common
    $flags = @(
        '/Q', "/O$work", "/F$Stem", "/DBuildDir=$work", "/DBundle=$Payload",
        "/DLabel=$label", "/DPackageVersion=$($manifest.desktop_build)", "/DRegistration=$registration",
        "/DGeneration=$generation"
    )
    if ($SigningThumbprint) {
        $tool = (Get-Command signtool.exe -CommandType Application).Source
        $sign = @('sign', '/sha1', $SigningThumbprint, '/fd', 'SHA256', '/tr',
                  'https://timestamp.digicert.com', '/td', 'SHA256')
        foreach ($name in 'ChemRefine.exe', 'ChemRefine-CLI.exe') {
            & $tool @sign "$work\$name"
            Assert-Signature "$work\$name"
        }
        $flags += '/DSignBuild'
        $flags += '/SChemRefineSign=$q' + $tool + '$q ' + ($sign -join ' ') + ' $f'
    }
    & $iscc @flags "$PSScriptRoot\installer.iss"
    Assert-Signature $installer
    Invoke-CheckedProcess $installer ($quiet + @('/SP-', "/DIR=`"$install`""))
    try {
        Assert-Signature $uninstall
        Assert-Signature $launcher
        Assert-Signature $cli
        if (-not (Test-Path -LiteralPath $shortcut -PathType Leaf)) {
            throw 'The installer did not create a Start menu shortcut.'
        }
        # WScript.Shell can transliterate the subscript in H₂O to ASCII. Read
        # the Unicode target through the Windows shell and compare literally.
        $shell = New-Object -ComObject Shell.Application
        $folder = $shell.NameSpace([IO.Path]::GetDirectoryName($shortcut))
        $entry = $folder.ParseName([IO.Path]::GetFileName($shortcut)).GetLink
        if (-not [string]::Equals($entry.Path, $launcher, [StringComparison]::OrdinalIgnoreCase) -or $entry.Arguments) {
            throw 'The shortcut must launch the installed copy directly.'
        }
        $savedPath = $env:PATH
        try {
            $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
            & "$runtime\python\python.exe" -I -B -X utf8 "$runtime\launch.py" --self-test
            Invoke-CheckedProcess $launcher @('--self-test')
            $engines = & $cli engines --json | ConvertFrom-Json
            if (-not $engines) {
                throw 'The installed console launcher returned no engine inventory.'
            }
        } finally {
            $env:PATH = $savedPath
        }
    } finally {
        Invoke-CheckedProcess $uninstall $quiet
    }
    foreach ($file in $shortcut, $launcher, $cli, "$runtime\python\python.exe", $registrationPath) {
        if (Test-Path -LiteralPath $file) {
            throw "Uninstall left a package entry at $file."
        }
    }
    Move-Item -LiteralPath $installer -Destination "$Output\$Stem.exe" -Force
} finally {
    Remove-Item -LiteralPath $work -Force -Recurse
}
