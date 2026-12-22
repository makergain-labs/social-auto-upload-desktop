; =====================================================================
; 撒豆自动投稿 (Sadou) — Inno Setup 6 Installer Script
;
; Invoked by packaging/windows/build.ps1:
;   ISCC.exe /DAppVersion=0.1.0 /DSourceDir="<staging>" /DOutputDir="<dist>" installer.iss
; Output: Sadou-Setup-<AppVersion>.exe
; =====================================================================

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef SourceDir
  #error Missing SourceDir: pass /DSourceDir=... pointing to the staged app directory
#endif
#ifndef OutputDir
  #define OutputDir "dist"
#endif
#ifndef ChineseIslFile
  #define ChineseIslFile "compiler:Languages\ChineseSimplified.isl"
#endif

#define MyAppName      "撒豆自动投稿"
#define MyAppShortName   "Sadou"
#define MyAppPublisher   "MakerGain Labs"
#define MyAppURL         "https://github.com/makergain-labs/social-auto-upload-desktop"
#define MyAppExeName     "sadou.exe"
#define LegacyAppExeName "sau-desktop.exe"

[Setup]
AppId={{8F2A9C31-5D4E-4B18-9A7C-6E2D1F0B3A88}
AppName={#MyAppName}
AppVersion={#AppVersion}
AppVerName={#MyAppName} {#AppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
DefaultDirName={autopf}\{#MyAppShortName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
DisableDirPage=no
UninstallDisplayIcon={app}\{#MyAppExeName}
OutputDir={#OutputDir}
OutputBaseFilename=Sadou-Setup-{#AppVersion}
Compression=lzma2/ultra
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
CloseApplicationsFilter=*.exe,*.dll
RestartApplications=no
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "chinesesimp"; MessagesFile: "{#ChineseIslFile}"
Name: "english";     MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\{#MyAppExeName}"; Flags: nowait postinstall; Check: ShouldRelaunchAfterSilentUpgrade

[UninstallDelete]
Type: filesandordirs; Name: "{app}\resources\embedded-python\__pycache__"

[Code]
function ShouldRelaunchAfterSilentUpgrade(): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
  begin
    if CompareText(ParamStr(I), '/RELAUNCH') = 0 then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

procedure RequestGracefulShutdownViaDaemon();
var
  ResultCode: Integer;
  PS: String;
begin
  PS :=
    '-NoProfile -ExecutionPolicy Bypass -Command "' +
    '$dirs = @(); ' +
    'if ($env:SADOU_HOME -and $env:SADOU_HOME.Trim()) { $dirs += $env:SADOU_HOME.Trim() }; ' +
    'if ($env:SAU_DESKTOP_HOME -and $env:SAU_DESKTOP_HOME.Trim()) { $dirs += $env:SAU_DESKTOP_HOME.Trim() }; ' +
    '$dirs += (Join-Path $env:USERPROFILE ''.sadou''); ' +
    '$dirs += (Join-Path $env:USERPROFILE ''.sau-desktop''); ' +
    'foreach ($dir in ($dirs | Select-Object -Unique)) { ' +
    '  $info = Join-Path $dir ''daemon.json''; ' +
    '  $tok  = Join-Path $dir ''daemon.token''; ' +
    '  if ((Test-Path $info) -and (Test-Path $tok)) { ' +
    '    try { ' +
    '      $j = Get-Content $info -Raw | ConvertFrom-Json; ' +
    '      $t = (Get-Content $tok -Raw).Trim(); ' +
    '      Invoke-RestMethod -Uri (''http://127.0.0.1:'' + $j.port + ''/api/v1/daemon/shutdown'') ' +
    '        -Method Post -Headers @{ Authorization = ''Bearer '' + $t } -TimeoutSec 2 | Out-Null ' +
    '    } catch {} ' +
    '  } ' +
    '}"';
  Exec('powershell.exe', PS, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function IsExeRunning(const ExeName: String): Boolean;
var
  ResultCode: Integer;
begin
  Exec('cmd.exe', '/C tasklist /FI "IMAGENAME eq ' + ExeName + '" /NH | find /I "' + ExeName + '" >nul',
       '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := (ResultCode = 0);
end;

function IsOurProcessRunning(): Boolean;
begin
  Result := IsExeRunning('{#MyAppExeName}') or IsExeRunning('{#LegacyAppExeName}');
end;

procedure TerminateOurProcesses();
var
  ResultCode: Integer;
  I: Integer;
begin
  if not IsOurProcessRunning() then
    Exit;
  RequestGracefulShutdownViaDaemon();
  Sleep(2000);
  Exec('cmd.exe', '/C taskkill /IM {#MyAppExeName} /T 2>nul', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec('cmd.exe', '/C taskkill /IM {#LegacyAppExeName} /T 2>nul', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  for I := 1 to 16 do
  begin
    if not IsOurProcessRunning() then
      Exit;
    Sleep(500);
  end;
  Exec('cmd.exe', '/C taskkill /IM {#MyAppExeName} /F /T 2>nul', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec('cmd.exe', '/C taskkill /IM {#LegacyAppExeName} /F /T 2>nul', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function InitializeSetup(): Boolean;
begin
  TerminateOurProcesses();
  Result := True;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  TerminateOurProcesses();
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  UserHome: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    UserHome := Trim(GetEnv('SADOU_HOME'));
    if UserHome = '' then
      UserHome := Trim(GetEnv('SAU_DESKTOP_HOME'));
    if UserHome = '' then
    begin
      UserHome := ExpandConstant('{%USERPROFILE}\.sadou');
      if (not DirExists(UserHome)) and DirExists(ExpandConstant('{%USERPROFILE}\.sau-desktop')) then
        UserHome := ExpandConstant('{%USERPROFILE}\.sau-desktop');
    end;
    if DirExists(UserHome) then
    begin
      if MsgBox(
        '是否同时删除本机账号 Profile 与投稿台账？' + #13#10 + #13#10 +
        '位置：' + UserHome + #13#10 +
        '选「是」= 一并删除   选「否」= 保留，下次重装可继续使用',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DelTree(UserHome, True, True, True);
      end;
    end;
  end;
end;
