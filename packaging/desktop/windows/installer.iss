; A stable per-edition registration points to a fresh private runtime per
; build. Inno keeps previous files in its uninstall log. No wildcard cleanup
; touches user-created content during an upgrade.
[Setup]
AppId={#Registration}
AppName={#Label}
AppVersion={#PackageVersion}
AppPublisher=ChemRefine
DefaultDirName={localappdata}\Programs\{#Label}
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
SetupIconFile={#BuildDir}\ChemRefine.ico
UninstallDisplayIcon={app}\ChemRefine.exe
#ifdef SignBuild
SignTool=ChemRefineSign
SignedUninstaller=yes
#endif

[Files]
Source: "{#Bundle}\*"; DestDir: "{app}\{#Generation}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#BuildDir}\ChemRefine.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BuildDir}\ChemRefine-CLI.exe"; DestDir: "{app}"; Flags: ignoreversion

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Icons]
Name: "{userprograms}\{#Label}"; Filename: "{app}\ChemRefine.exe"; WorkingDir: "{app}"
Name: "{userdesktop}\{#Label}"; Filename: "{app}\ChemRefine.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\ChemRefine.exe"; Description: "Open {#Label}"; Flags: nowait postinstall skipifsilent
