#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef PortablePath
  #error PortablePath must point to the tested PyInstaller one-folder bundle
#endif
#ifndef OutputPath
  #error OutputPath must be defined
#endif

[Setup]
AppId={{F30C0B70-7665-4863-9AB8-25FA5A5F0CFB}
AppName=VEXORA
AppVersion={#AppVersion}
AppPublisher=VEXORA
DefaultDirName={localappdata}\Programs\VEXORA
DefaultGroupName=VEXORA
OutputDir={#OutputPath}
OutputBaseFilename=VEXORA-{#AppVersion}-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\VEXORA.exe
DisableProgramGroupPage=yes
CloseApplications=yes
RestartApplications=no
SetupIconFile=..\desktop\assets\vexora.ico

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Files]
Source: "{#PortablePath}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\VEXORA"; Filename: "{app}\VEXORA.exe"
Name: "{userdesktop}\VEXORA"; Filename: "{app}\VEXORA.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\VEXORA.exe"; Description: "{cm:LaunchProgram,VEXORA}"; Flags: nowait postinstall skipifsilent
