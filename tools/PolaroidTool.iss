; Inno Setup 7 script for Polaroid Tool 2.2.0
#define MyAppName "Polaroid Tool"
#define MyAppVersion "2.2.0"
#define MyAppPublisher "Polaroid Tool contributors"
#define MyAppExeName "PolaroidTool.exe"

[Setup]
AppId={{C4D2F7A1-6E3B-4A58-9B0C-7F2D5E8A1B34}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppCopyright=Copyright (c) 2026 Polaroid Tool contributors
VersionInfoVersion={#MyAppVersion}.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppName} setup
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
DefaultDirName={autopf}\PolaroidTool
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist\installer
OutputBaseFilename=PolaroidTool-Setup-2.2.0
SetupIconFile=..\assets\polaroid_tool.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
LicenseFile=..\LICENSE
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=auto
LanguageDetectionMethod=uilanguage

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "ukrainian"; MessagesFile: "compiler:Languages\Ukrainian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce
Name: "associateproject"; Description: "Связать файлы .ptproj и .ptpack с Polaroid Tool"; GroupDescription: "Интеграция в проводник"; Flags: unchecked

[Files]
Source: "..\dist\portable\PolaroidTool\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\cli\PolaroidToolCLI.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.en.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\CHANGELOG.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Comment: "Polaroid Tool — моментальные фотографии"
Name: "{group}\Polaroid Tool CLI"; Filename: "{app}\PolaroidToolCLI.exe"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\Инструкция (README)"; Filename: "{app}\README.md"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Comment: "Polaroid Tool"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent

[Registry]
Root: HKCU; Subkey: "Software\Classes\.ptproj"; ValueType: string; ValueName: ""; ValueData: "PolaroidTool.Project"; Flags: uninsdeletevalue; Tasks: associateproject
Root: HKCU; Subkey: "Software\Classes\PolaroidTool.Project"; ValueType: string; ValueName: ""; ValueData: "Polaroid Tool project"; Flags: uninsdeletekey; Tasks: associateproject
Root: HKCU; Subkey: "Software\Classes\PolaroidTool.Project\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\{#MyAppExeName},0"; Tasks: associateproject
Root: HKCU; Subkey: "Software\Classes\PolaroidTool.Project\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Tasks: associateproject
Root: HKCU; Subkey: "Software\Classes\.ptpack"; ValueType: string; ValueName: ""; ValueData: "PolaroidTool.Pack"; Flags: uninsdeletevalue; Tasks: associateproject
Root: HKCU; Subkey: "Software\Classes\PolaroidTool.Pack"; ValueType: string; ValueName: ""; ValueData: "Polaroid Tool portable project"; Flags: uninsdeletekey; Tasks: associateproject
Root: HKCU; Subkey: "Software\Classes\PolaroidTool.Pack\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\{#MyAppExeName},0"; Tasks: associateproject
Root: HKCU; Subkey: "Software\Classes\PolaroidTool.Pack\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Tasks: associateproject

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.export_cache"
Type: filesandordirs; Name: "{app}\.project_cache"
