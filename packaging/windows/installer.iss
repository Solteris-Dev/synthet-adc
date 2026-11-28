; Inno Setup script for the Windows installer. Build the app folder first
; (see synthet-adc.spec), then from the repo root:
;
;     iscc /DAppVersion=0.3.0b1 packaging\windows\installer.iss
;
; Output: dist\synthet-adc-<version>-windows-setup.exe
; Installs per user (no administrator prompt) with a Start Menu entry and an
; uninstaller under Settings > Apps.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
; Never change AppId: it is how an update finds the previous install.
AppId={{6B1E3F0A-7C52-4E0B-9B5E-5A1D0C4E8A27}
AppName=synthet-adc
AppVersion={#AppVersion}
AppPublisher=Solteris-Dev
AppPublisherURL=https://github.com/Solteris-Dev/synthet-adc
AppSupportURL=https://github.com/Solteris-Dev/synthet-adc/issues
DefaultDirName={autopf}\synthet-adc
DefaultGroupName=synthet-adc
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=..\..\LICENSE
SourceDir=.
OutputDir=..\..\dist
OutputBaseFilename=synthet-adc-{#AppVersion}-windows-setup
UninstallDisplayIcon={app}\synthet-adc.exe
; Made from icons-and-assets\synthet-adc.png when the app folder is built.
SetupIconFile=..\..\build\synthet-adc.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

; An update installs over the old folder. Clear the old libraries first so a
; file this version no longer ships cannot be loaded by the new exe.
[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\..\dist\synthet-adc\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\synthet-adc"; Filename: "{app}\synthet-adc.exe"
Name: "{autodesktop}\synthet-adc"; Filename: "{app}\synthet-adc.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\synthet-adc.exe"; Description: "{cm:LaunchProgram,synthet-adc}"; Flags: nowait postinstall skipifsilent
