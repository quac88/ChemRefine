#requires -Version 7.4
# Only use with an isolated hosted runner and the protected signing environment.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
if (-not $IsWindows -or $env:GITHUB_ACTIONS -ne 'true' -or $env:CHEMREFINE_CHANNEL -eq 'preview') {
    throw 'Signing requires a Windows release runner.'
}
if ($env:CHEMREFINE_SIGNER_THUMBPRINT -notmatch '^[0-9a-fA-F]{40}$') {
    throw 'Provide the expected Windows signing identity.'
}
$path = Join-Path $env:RUNNER_TEMP ([Guid]::NewGuid().ToString() + '.pfx')
$cert = $null
try {
    $pass = ConvertTo-SecureString -String $env:CHEMREFINE_WINDOWS_PASSWORD -AsPlainText -Force
    [IO.File]::WriteAllBytes($path,[Convert]::FromBase64String($env:CHEMREFINE_WINDOWS_CERTIFICATE))
    $cert = Import-PfxCertificate -FilePath $path -Password $pass -CertStoreLocation 'Cert:\CurrentUser\My'
    Remove-Item -LiteralPath $path -Force
    Remove-Item -LiteralPath Env:\CHEMREFINE_WINDOWS_CERTIFICATE,Env:\CHEMREFINE_WINDOWS_PASSWORD
    if (-not $cert.HasPrivateKey -or $cert.Thumbprint -ne $env:CHEMREFINE_SIGNER_THUMBPRINT) {
        throw 'The publisher identity does not match.'
    }
    $kit = Get-ChildItem -Path (Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\bin\*\x64\signtool.exe') |
        Sort-Object FullName -Descending | Select-Object -First 1
    $env:PATH = $kit.DirectoryName + ';' + $env:PATH
    $build = @{
        Payload = "$env:RUNNER_TEMP\app"
        Output = "$env:RUNNER_TEMP\installers"
        Stem = $env:STEM
        Edition = $env:EDITION
        Version = $env:VERSION
        SigningThumbprint = $cert.Thumbprint
    }
    & "$PSScriptRoot\build.ps1" @build
} finally {
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
    if ($null -ne $cert) { Remove-Item -LiteralPath $cert.PSPath -DeleteKey }
}
