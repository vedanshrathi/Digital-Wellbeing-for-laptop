; Per-user Windows installer. The app data directory lives outside {app}.
#ifndef AppVersion
  #define AppVersion "0.9.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist"
#endif
#ifndef PublisherThumbprint
  #define PublisherThumbprint ""
#endif

[Setup]
AppId={{B7BB8877-74CE-4DCB-9D56-EC8C6A16D78B}
AppName=Digital Wellbeing
AppVersion={#AppVersion}
AppPublisher=Digital Wellbeing
DefaultDirName={localappdata}\Programs\DigitalWellbeing
DefaultGroupName=Digital Wellbeing
OutputDir=..\build\ci-dist
OutputBaseFilename=DigitalWellbeingSetup
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\DigitalWellbeing.exe
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=no
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "{#SourceDir}\DigitalWellbeing.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Digital Wellbeing"; Filename: "{app}\DigitalWellbeing.exe"
Name: "{autodesktop}\Digital Wellbeing"; Filename: "{app}\DigitalWellbeing.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\DigitalWellbeing"; ValueType: string; ValueName: "UpdateSignerThumbprint"; ValueData: "{#PublisherThumbprint}"; Flags: uninsdeletevalue uninsdeletekeyifempty

[Run]
Filename: "{app}\DigitalWellbeing.exe"; Description: "Launch Digital Wellbeing"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{app}\DigitalWellbeing.exe"; Parameters: "stop"; Flags: runhidden waituntilterminated skipifdoesntexist

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    RegDeleteValue(HKEY_CURRENT_USER,
      'Software\Microsoft\Windows\CurrentVersion\Run', 'DigitalWellbeing');
  end;
end;
