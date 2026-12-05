; stxdesk 安装器 · Inno Setup 6
;
; 编译：
;   iscc setup.iss
;   产物：dist/stxdesk-Setup.exe
;
; 用法：
;   stxdesk-Setup.exe                 正常安装向导
;   stxdesk-Setup.exe /SILENT         静默（显示进度）
;   stxdesk-Setup.exe /VERYSILENT /SUPPRESSMSGBOXES    完全静默（自动更新用）
;
; ==================================================================
; ★ 为什么用 onedir + 安装器，而不是 onefile
;   onefile 每次启动解压 8~15 秒，且 __file__ 指向临时目录，
;   配置/日志/设备号全部丢失（详见 build.spec 的说明）。
;   onedir + Inno 是 ToDesk / 向日葵的标准做法。
; ==================================================================
;
; ★ 升级必须保留 data/
;   data/config.json 里是设备号和 PIN。用户升级后如果设备号变了，
;   他自己记的号就失效了，所有控制端都要重新配对。
;   所以 [Files] 里 data 目录用 `onlyifdoesntexist` + `uninsneveruninstall`。

#define AppName "stxdesk"
#define AppVersion "0.1.0"
#define AppPublisher "Mint-xx"
#define AppExe "stxdesk-host.exe"
#define AppURL "https://github.com/Mint-xx/stxdesk"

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

; ★ 默认装到 D 盘（用户要求）。
;   但 lowest 权限下不能写 D:\ 根目录（需要管理员），
;   所以用 {localappdata} 做基准会把路径变成
;   C:\Users\xxx\AppData\Local\stxdesk —— 不满足"装 D 盘"。
;
;   实际做法：[Code] 段里的 GetDefaultDirName() 动态判断：
;     · D 盘存在且可写 → D:\stxdesk
;     · 否则          → {localappdata}\Programs\stxdesk
;   这样既能装 D 盘，又不需要提权。
DefaultDirName={code:GetDefaultDirName}
; 允许用户改路径
DisableDirPage=no

DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
AllowNoIcons=yes

; ★ 权限模型：默认非管理员安装（lowest），只在需要时提权
;   为什么改成 lowest：
;     未签名的安装器 + admin 会触发 UAC 弹窗。企业环境/远程桌面/
;     自动化部署下这个弹窗会直接阻塞整个安装（实测：进程静默退出，
;     连日志都不生成）。
;   lowest 模式下装到 %LOCALAPPDATA%\Programs\stxdesk（用户目录，可写），
;     只有"添加防火墙规则"这一个可选任务需要提权，用 runasoriginaluser
;     之外的方式单独处理（netsh 在非管理员下会失败，此时跳过并提示）。
;   用户仍可通过 PrivilegesRequiredOverridesAllowed=dialog 主动选择
;     "为所有用户安装"（会走 UAC）。
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog

; 输出
OutputDir=dist
OutputBaseFilename=stxdesk-Setup
SetupIconFile=assets\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}

; 压缩：lzma2/max 比默认小 30%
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

; 关闭旧版本（升级时会自动先卸载旧文件）
CloseApplications=yes
RestartApplications=no

; 签名（有证书时取消注释）
; SignTool=signtool sign /fd sha256 /tr http://timestamp.digicert.com /td sha256 /a $f
; SignedUninstaller=yes

[Languages]
Name: "chinese"; MessagesFile: "compiler:Default.isl"

[Tasks]
; ★ 快捷方式可选（用户要求）
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"; Flags: checkedonce
Name: "startup"; Description: "开机自动启动（静默进入托盘）"; GroupDescription: "附加任务:"; Flags: checkedonce
Name: "firewall"; Description: "添加防火墙规则（推荐，否则首次连接会被拦截）"; GroupDescription: "附加任务:"; Flags: checkedonce

[Files]
; ---- 主程序（onedir 全部文件）
Source: "dist\stxdesk-host\*"; DestDir: "{app}"; \
  Flags: ignoreversion recursesubdirs createallsubdirs

; ---- 用户数据目录：升级时绝对不覆盖
;   ★ 这是设备号 / PIN 的存放位置。用 onlyifdoesntexist 保证
;     已存在时跳过，uninsneveruninstall 保证卸载时不删。
Source: "assets\layout.json"; DestDir: "{app}\data\assets"; \
  Flags: onlyifdoesntexist uninsneveruninstall

; ---- 文档
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion isreadme

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\查看接入码"; Filename: "{app}\{#AppExe}"; Parameters: "--show-code"
Name: "{group}\运行自检"; Filename: "{app}\{#AppExe}"; Parameters: "--diagnose"
Name: "{group}\卸载 {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
; ---- 防火墙（可选任务）
;   ★ lowest 权限下 netsh 会失败（需要管理员）。
;   用 Check: IsAdminInstallMode 判断：只有提权安装时才执行。
;   非提权时改由程序首次启动的自检提示用户（diagnostics.py 的 firewall 项）。
Filename: "netsh"; \
  Parameters: "advfirewall firewall add rule name=""stxdesk"" dir=in action=allow program=""{app}\{#AppExe}"" enable=yes profile=any"; \
  Flags: runhidden; Tasks: firewall; Check: IsAdminInstallMode
Filename: "netsh"; \
  Parameters: "advfirewall firewall add rule name=""stxdesk-TCP-8443"" dir=in action=allow protocol=TCP localport=8443"; \
  Flags: runhidden; Tasks: firewall; Check: IsAdminInstallMode
Filename: "netsh"; \
  Parameters: "advfirewall firewall add rule name=""stxdesk-UDP-8443"" dir=in action=allow protocol=UDP localport=8443"; \
  Flags: runhidden; Tasks: firewall; Check: IsAdminInstallMode

; ---- 安装完启动（静默安装时不弹）
Filename: "{app}\{#AppExe}"; Description: "立即运行 {#AppName}"; \
  Flags: nowait postinstall skipifsilent

; ---- 开机自启任务：写注册表后不重复启动
Filename: "{app}\{#AppExe}"; Parameters: "--tray --silent"; \
  Flags: nowait runhidden; Tasks: startup; Check: not WizardSilent

[Registry]
; ---- 开机自启（HKCU，不需额外权限）
;   ★ 加 --silent 让启动完全静默（无窗口闪烁）
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; \
  ValueType: string; ValueName: "stxdesk"; \
  ValueData: """{app}\{#AppExe}"" --tray --silent"; \
  Flags: uninsdeletevalue; Tasks: startup

[UninstallRun]
; ---- 卸载前先杀进程，否则文件被占用删不掉
Filename: "taskkill"; Parameters: "/F /IM {#AppExe}"; \
  Flags: runhidden; RunOnceId: "KillApp"
; ---- 清防火墙规则
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""stxdesk"""; \
  Flags: runhidden; RunOnceId: "DelFw1"
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""stxdesk-TCP-8443"""; \
  Flags: runhidden; RunOnceId: "DelFw2"
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""stxdesk-UDP-8443"""; \
  Flags: runhidden; RunOnceId: "DelFw3"

[UninstallDelete]
; ---- 只删运行时产物，保留 data\（设备号/PIN/用户布局）
Type: filesandordirs; Name: "{app}\logs"
Type: filesandordirs; Name: "{app}\__pycache__"
Type: filesandordirs; Name: "{app}\_internal\__pycache__"
; ★ 注意：不删 {app}\data —— 那是用户配置

[Code]
{ ================================================================== }
{ 默认安装目录：优先 D 盘，其次用户目录                                }
{                                                                     }
{ ★ 关键：这个函数绝不能做文件 IO（DirExists 之外）、绝不能抛异常。   }
{   实测教训：里面调 ForceDirectories/SaveStringToFile 时，若目录     }
{   不可写会抛异常 → 整个 Setup 在初始化阶段静默退出（退出码 0、      }
{   日志都不生成、没有任何提示），极难排查。                          }
{   只做纯路径字符串判断，写入权限交给安装时自然失败并报错。          }
{ ================================================================== }
function GetDefaultDirName(Param: String): String;
var
  Drive: String;
begin
  { 默认回退：用户目录（一定可写） }
  Result := ExpandConstant('{localappdata}\Programs\{#AppName}');

  { 有 D 盘就用 D 盘 —— 只判断存在性，不判断可写性 }
  Drive := 'D:\';
  if DirExists(Drive) then
    Result := 'D:\{#AppName}';
end;

{ ================================================================== }
{ 安装前检查：是否已有实例在跑                                       }
{ ================================================================== }
function IsAppRunning(): Boolean;
var
  ResultCode: Integer;
begin
  Result :=
    Exec('cmd.exe',
         '/c tasklist /FI "IMAGENAME eq {#AppExe}" | find "{#AppExe}" >nul',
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
      Sleep(1500);
    end
    else
      Result := False;
  end;
end;

{ ================================================================== }
{ 升级检测：告知用户设备号会被保留                                   }
{ ================================================================== }
function GetPreviousVersion(): String;
begin
  Result := '';
  if RegQueryStringValue(HKCU,
       'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#SetupSetting("AppId")}_is1',
       'DisplayVersion', Result) then
  begin
    { 拿到了旧版本号 }
  end
  else
    Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  PrevVer, CfgPath: String;
  Lines: TArrayOfString;
  i: Integer;
  DevId: String;
begin
  if CurStep = ssInstall then
  begin
    PrevVer := GetPreviousVersion();
    if PrevVer <> '' then
      Log('检测到旧版本：' + PrevVer + '，将保留 data 目录');
  end;

  if CurStep = ssPostInstall then
  begin
    { 若已有 config.json（升级场景），提示设备号未变 }
    CfgPath := ExpandConstant('{app}\data\config.json');
    DevId := '';
    if FileExists(CfgPath) then
    begin
      if LoadStringsFromFile(CfgPath, Lines) then
        for i := 0 to GetArrayLength(Lines) - 1 do
        begin
          if Pos('"device_id"', Lines[i]) > 0 then
          begin
            DevId := Lines[i];
            Break;
          end;
        end;
    end;

    if DevId <> '' then
      MsgBox('安装完成。' + #13#10 + #13#10 +
             '已保留原有配置（设备号未变）：' + #13#10 + CfgPath + #13#10 + #13#10 +
             '程序启动后主界面会显示设备号与访问码，' +
             '也可以右键托盘图标选「查看接入码」。',
             mbInformation, MB_OK);
  end;
end;

{ ================================================================== }
{ 卸载时提示保留的配置                                               }
{ ================================================================== }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    if DirExists(ExpandConstant('{app}\data')) then
      MsgBox('已卸载程序，但保留了配置目录：' + #13#10 +
             ExpandConstant('{app}\data') + #13#10 + #13#10 +
             '其中包含设备号与访问码。如需彻底清除，请手动删除该目录。',
             mbInformation, MB_OK);
  end;
end;
