; stxdesk 安装器 · Inno Setup 脚本
;
; 编译：
;   1. 装 Inno Setup 6（https://jrsoftware.org/isinfo.php）
;   2. iscc setup.iss
;   产物：dist/stxdesk-Setup.exe
;
; 用法：
;   dist\stxdesk-Setup.exe            正常安装向导
;   dist\stxdesk-Setup.exe /SILENT   静默安装（自动更新用）
;   dist\stxdesk-Setup.exe /VERYSILENT /SUPPRESSMSGBOXES   完全静默
;   dist\stxdesk-Setup.exe /UNINSTALL 卸载
;
; ★ 为什么用 Inno Setup 而不是 PyInstaller 嵌套（SFX）
;   SFX 没有卸载入口、没有开始菜单、不能注册文件关联，
;   而且自解压过程会被杀软当成可疑行为。
;   Inno 是签名白名单里的成熟方案，用户信任度高。

#define AppName "stxdesk"
#define AppVersion "0.1.0"
#define AppPublisher "stxdesk"
#define AppExe "stxdesk-host.exe"
#define AppURL "https://xiaoxue1.cc.cd"

[Setup]
; ★ AppId 一旦发布就不能改，否则升级会变成"装了两份"
AppId={{8F3A2C71-9E4D-4B15-8A6C-1D7E5F90B243}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}
AppUpdatesURL={#AppURL}

; 默认装到 Program Files\stxdesk
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
AllowNoIcons=yes

; 需要管理员权限（写 Program Files + 防火墙规则）
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog

; 输出
OutputDir=dist
OutputBaseFilename=stxdesk-Setup
SetupIconFile=assets\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}

; 压缩：lzma2/max 比默认小 30%，安装稍慢但值得
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes

; 界面
WizardStyle=modern
WizardSizePercent=110
WizardResizable=no
DisableWelcomePage=no
ShowLanguageDialog=auto

; 系统要求
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

; 签名（有证书时取消注释，并填上证书信息）
; SignTool=signtool sign /fd sha256 /tr http://timestamp.digicert.com /td sha256 /a $f
; SignedUninstaller=yes

[Languages]
Name: "chinese"; MessagesFile: "compiler:Default.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"
Name: "startup"; Description: "开机自动启动（推荐）"; GroupDescription: "附加任务:"
Name: "firewall"; Description: "添加防火墙规则（推荐）"; GroupDescription: "附加任务:"

[Files]
; EXE 本体
Source: "dist\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion

; 布局配置（用户可改，升级时不覆盖）
Source: "assets\layout.json"; DestDir: "{app}\assets"; Flags: onlyifdoesntexist uninsneveruninstall

; 图标
Source: "assets\icon.ico"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "assets\icon.png"; DestDir: "{app}\assets"; Flags: ignoreversion

; 说明
Source: "README.md"; DestDir: "{app}"; Flags: ignoreversion isreadme

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\查看接入码"; Filename: "{app}\{#AppExe}"; Parameters: "--show-code"
Name: "{group}\卸载 {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
; ---- 防火墙规则（可选任务）
Filename: "netsh"; Parameters: "advfirewall firewall add rule name=""stxdesk"" dir=in action=allow program=""{app}\{#AppExe}"" enable=yes profile=any"; Flags: runhidden; Tasks: firewall
Filename: "netsh"; Parameters: "advfirewall firewall add rule name=""stxdesk-tcp"" dir=in action=allow protocol=TCP localport=8443"; Flags: runhidden; Tasks: firewall
Filename: "netsh"; Parameters: "advfirewall firewall add rule name=""stxdesk-udp"" dir=in action=allow protocol=UDP localport=8443"; Flags: runhidden; Tasks: firewall

; ---- 安装完直接启动
Filename: "{app}\{#AppExe}"; Description: "立即运行 {#AppName}"; Flags: nowait postinstall skipifsilent

Filename: "{app}\{#AppExe}"; Parameters: "--tray"; Flags: nowait runhidden; Tasks: startup

[Registry]
; ---- 开机自启（HKCU，不需要额外权限）
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; \
  ValueType: string; ValueName: "stxdesk"; \
  ValueData: """{app}\{#AppExe}"" --tray"; \
  Flags: uninsdeletevalue; Tasks: startup

; ---- 卸载时保留用户配置（config.json 里有设备号和 PIN）
;   如果用户想彻底清掉，得手动删 %LOCALAPPDATA%\stxdesk

[UninstallRun]
; 卸载前先杀掉进程，否则文件被占用删不掉
Filename: "taskkill"; Parameters: "/F /IM {#AppExe}"; Flags: runhidden; RunOnceId: "KillApp"
; 清防火墙规则
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""stxdesk"""; Flags: runhidden; RunOnceId: "DelFw"
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""stxdesk-tcp"""; Flags: runhidden; RunOnceId: "DelFwTcp"
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""stxdesk-udp"""; Flags: runhidden; RunOnceId: "DelFwUdp"

[UninstallDelete]
; 清运行时产物（临时解包目录、日志）
Type: filesandordirs; Name: "{localappdata}\stxdesk\rt"
Type: filesandordirs; Name: "{app}\logs"
Type: filesandordirs; Name: "{app}\__pycache__"

[Code]
{ ------------------------------------------------------------------ }
{ 安装前检查：是否已有实例在跑                                     }
{ ------------------------------------------------------------------ }
function IsAppRunning(): Boolean;
var
  ResultCode: Integer;
begin
  Result :=
    Exec('cmd.exe', '/c tasklist /FI "IMAGENAME eq {#AppExe}" | find "{#AppExe}" >nul',
         '', SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
end;

function InitializeSetup(): Boolean;
var
  ResultCode: Integer;
begin
  Result := True;
  if IsAppRunning() then
  begin
    if MsgBox('stxdesk 正在运行。继续安装会先关闭它，是否继续？',
              mbConfirmation, MB_YESNO) = IDYES then
    begin
      Exec('taskkill', '/F /IM {#AppExe}', '', SW_HIDE,
           ewWaitUntilTerminated, ResultCode);
      Sleep(1200);
    end
    else
      Result := False;
  end;
end;

{ ------------------------------------------------------------------ }
{ 显示设备号 / PIN 提示（安装完成后）                              }
{ ------------------------------------------------------------------ }
procedure CurStepChanged(CurStep: TSetupStep);
var
  CfgPath: String;
  Lines: TArrayOfString;
  i: Integer;
  DevId, Pin: String;
begin
  if CurStep = ssPostInstall then
  begin
    { 首次安装不会生成 config.json（要等程序跑一次），所以这里只做提示 }
    CfgPath := ExpandConstant('{app}\config.json');
    DevId := '';
    Pin := '';
    if FileExists(CfgPath) then
    begin
      if LoadStringsFromFile(CfgPath, Lines) then
        for i := 0 to GetArrayLength(Lines) - 1 do
        begin
          if Pos('"device_id"', Lines[i]) > 0 then
            DevId := Lines[i];
          if Pos('"pin"', Lines[i]) > 0 then
            Pin := Lines[i];
        end;
    end;
    if DevId <> '' then
      MsgBox('安装完成。' + #13#10 + #13#10 +
             '设备号与访问码已写入：' + #13#10 + CfgPath + #13#10 + #13#10 +
             '程序启动后主界面会显示它们，也可以右键托盘图标选「查看接入码」。',
             mbInformation, MB_OK);
  end;
end;
