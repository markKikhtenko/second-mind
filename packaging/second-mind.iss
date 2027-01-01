#define MyAppName "Second Mind"
#ifndef MyAppVersion
  #define MyAppVersion "0.10.3"
#endif
#define MyAppPublisher "Second Mind Contributors"
#define MyAppExeName "second-mind-desktop.exe"

[Setup]
AppId={{C79AF758-B96B-40A0-AF5C-684274A3358B}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
VersionInfoVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL=https://github.com/markKikhtenko/second-mind
AppSupportURL=https://github.com/markKikhtenko/second-mind/issues
AppUpdatesURL=https://github.com/markKikhtenko/second-mind/releases
DefaultDirName={localappdata}\Programs\Second Mind
DefaultGroupName=Second Mind
DisableProgramGroupPage=yes
OutputDir=..\dist\installer
OutputBaseFilename=Second-Mind-Setup-{#MyAppVersion}
Compression=lzma2/ultra64
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
WizardStyle=modern
CloseApplications=force
RestartApplications=no
UsePreviousAppDir=yes
UninstallDisplayIcon={app}\second-mind-desktop\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
SetupLogging=yes
SetupIconFile=app-icon.ico

[Files]
Source: "..\dist\second-mind-core\*"; DestDir: "{app}\second-mind-core"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\second-mind-desktop\*"; DestDir: "{app}\second-mind-desktop"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\second-mind-mcp\*"; DestDir: "{app}\second-mind-mcp"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\second-mind-updater.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "app-icon.ico"; DestDir: "{app}"; Flags: ignoreversion

[Tasks]
Name: "desktopicon"; Description: "Создать ярлык на рабочем столе"; GroupDescription: "Ярлыки:"
Name: "autostart"; Description: "Запускать фоновый Core при входе в Windows"; GroupDescription: "Автозапуск:"

[Icons]
Name: "{group}\Second Mind"; Filename: "{app}\second-mind-desktop\{#MyAppExeName}"; IconFilename: "{app}\app-icon.ico"; IconIndex: 0; Check: ShouldCreateApplicationShortcuts
Name: "{group}\Удалить Second Mind"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Second Mind"; Filename: "{app}\second-mind-desktop\{#MyAppExeName}"; IconFilename: "{app}\app-icon.ico"; IconIndex: 0; Tasks: desktopicon; Check: ShouldCreateApplicationShortcuts

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "SecondMindCore"; ValueData: """{app}\second-mind-core\second-mind-core.exe"""; Flags: uninsdeletevalue; Tasks: autostart; Check: ShouldApplyInitialOptions

[Run]
Filename: "{app}\second-mind-desktop\{#MyAppExeName}"; Description: "Запустить Second Mind"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\second-mind-core"
Type: filesandordirs; Name: "{app}\second-mind-desktop"
Type: filesandordirs; Name: "{app}\second-mind-mcp"
Type: files; Name: "{app}\second-mind-updater.exe"

[Code]
var
  ExistingInstallation: Boolean;

function IsRepairMode: Boolean;
begin
  Result := CompareText(ExpandConstant('{param:REPAIR|0}'), '1') = 0;
end;

function ShouldCreateApplicationShortcuts: Boolean;
begin
  { Inno reprocesses [Icons] on an in-place install. Skipping these entries is
    essential: Explorer stores desktop coordinates against the existing .lnk
    object, and an updater must not recreate a shortcut the user deleted. }
  Result := (not ExistingInstallation) or IsRepairMode;
end;

function ShouldApplyInitialOptions: Boolean;
begin
  { GUI-managed autostart is user state and must survive an update unchanged. }
  Result := (not ExistingInstallation) or IsRepairMode;
end;

procedure InitializeWizard();
var
  UninstallKey: String;
begin
  { The application directory constant is not initialized when InitializeWizard
    runs in silent mode. The stable Inno uninstall key is available at this point
    and also distinguishes a normal update from an explicit repair of an
    unregistered directory. }
  UninstallKey :=
    'Software\Microsoft\Windows\CurrentVersion\Uninstall\{C79AF758-B96B-40A0-AF5C-684274A3358B}_is1';
  ExistingInstallation := RegKeyExists(HKCU, UninstallKey) or
    RegKeyExists(HKLM, UninstallKey);
end;

procedure SHChangeNotify(EventId: Integer; Flags: Cardinal; Item: String; Reserved: Integer);
  external 'SHChangeNotify@shell32.dll stdcall';

const
  SHCNE_UPDATEITEM = $00002000;
  SHCNF_PATHW = $0005;

procedure NotifyIconChange(Path: String);
begin
  if FileExists(Path) then
    SHChangeNotify(SHCNE_UPDATEITEM, SHCNF_PATHW, Path, 0);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    { Notify Explorer about the replaced icon and its consumers in place. }
    NotifyIconChange(ExpandConstant('{app}\app-icon.ico'));
    NotifyIconChange(ExpandConstant('{app}\second-mind-desktop\{#MyAppExeName}'));
    NotifyIconChange(ExpandConstant('{autodesktop}\Second Mind.lnk'));
    NotifyIconChange(ExpandConstant('{group}\Second Mind.lnk'));
  end;
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
end;
