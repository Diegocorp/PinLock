; PinLock installer (Inno Setup 6). Built by build.ps1, which passes the version:
;   ISCC.exe /DAppVersion=0.2.0 installer\PinLock.iss
; Installs for the current user only (no admin rights) into
; %LOCALAPPDATA%\Programs\PinLock.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
; Never change AppId: upgrades and the uninstaller find PinLock by it.
AppId={{54BBBF21-32E3-4AFD-B2AB-B6FEBD757A56}
AppName=PinLock
AppVersion={#AppVersion}
AppVerName=PinLock {#AppVersion}
DefaultDirName={autopf}\PinLock
DisableDirPage=auto
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=PinLock-Setup-{#AppVersion}
SetupIconFile=..\build\PinLock.ico
UninstallDisplayIcon={app}\PinLock.exe
UninstallDisplayName=PinLock
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName=PinLock
VersionInfoDescription=PinLock Setup
; PinLock holds this mutex while it runs. Setup and the uninstaller wait for
; the user to quit it from the tray (which needs the PIN and gives back any
; hidden windows) instead of killing it.
AppMutex=PinLock.SingleInstance
SetupMutex=PinLockSetup
CloseApplications=no
RestartApplications=no

[Messages]
SetupAppRunningError=PinLock is running.%n%nQuit it from its padlock icon in the notification area (this needs your PIN), then click OK. Click Cancel to stop the installation.
UninstallAppRunningError=PinLock is running.%n%nQuit it from its padlock icon in the notification area (this needs your PIN), then click OK. Click Cancel to stop uninstalling.

[Tasks]
; Offered on a fresh install only. An upgrade keeps whatever is set now
; (the user may have changed it in PinLock's Settings since).
Name: "startup"; Description: "Start PinLock when I sign in to Windows (recommended: it only protects your apps while it runs)"; Check: not IsUpgrade
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\build\out\PinLock.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\PinLock"; Filename: "{app}\PinLock.exe"; Comment: "Lock the apps you choose behind a PIN"
Name: "{autodesktop}\PinLock"; Filename: "{app}\PinLock.exe"; Tasks: desktopicon

[Registry]
; Fresh install, task ticked: start at sign-in (the same entry PinLock's own
; Settings checkbox uses), and clear a "disabled" mark Task Manager may have
; left, or Windows skips it.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "PinLock"; ValueData: """{app}\PinLock.exe"" --startup"; Tasks: startup; Check: not IsUpgrade
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"; ValueType: none; ValueName: "PinLock"; Flags: deletevalue; Tasks: startup; Check: not IsUpgrade
; Fresh install, task unticked: remove an entry left by an earlier copy.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "PinLock"; Flags: deletevalue; Tasks: not startup; Check: not IsUpgrade
; Upgrade with start at sign-in on: keep it on, pointing at this install.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "PinLock"; ValueData: """{app}\PinLock.exe"" --startup"; Check: IsUpgrade and StartedAtSignIn
; Uninstall always removes both, whoever created them.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "PinLock"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"; ValueType: none; ValueName: "PinLock"; Flags: uninsdeletevalue

[Run]
Filename: "{app}\PinLock.exe"; Description: "Start PinLock now"; Flags: nowait postinstall skipifsilent

[Code]
const
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{54BBBF21-32E3-4AFD-B2AB-B6FEBD757A56}_is1';
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';

var
  Upgrading, AutoStartOn: Boolean;

function InitializeSetup: Boolean;
begin
  // Decided once, before anything is changed.
  Upgrading := RegValueExists(HKCU, UninstallKey, 'UninstallString');
  AutoStartOn := RegValueExists(HKCU, RunKey, 'PinLock');
  Result := True;
end;

function IsUpgrade: Boolean;
begin
  Result := Upgrading;
end;

function StartedAtSignIn: Boolean;
begin
  Result := AutoStartOn;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Legacy, Note: String;
begin
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then
  begin
    // Settings converted from Mullvad Locker stay in its old folder; PinLock
    // would convert them again on a reinstall, so they go too.
    Legacy := ExpandConstant('{userappdata}\MullvadLocker');
    Note := '';
    if DirExists(Legacy) then
      Note := #13#10#13#10 + 'This also deletes the old Mullvad Locker settings they were converted from.';
    // (No line may start with "#": the preprocessor would read it as a directive.)
    if MsgBox('Also delete your PinLock settings (the list of protected apps and your PIN)?' + Note + #13#10#13#10 +
              'Choose No to keep them for a later reinstall.',
              mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
    begin
      DelTree(ExpandConstant('{userappdata}\PinLock'), True, True, True);
      if DirExists(Legacy) then
        DelTree(Legacy, True, True, True);
    end;
  end;
end;
