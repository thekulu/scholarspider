[Setup]
AppId=org.scholarspider.desktop
AppName=ScholarSpider
AppVersion={#ProjectVersion}
AppPublisher=ScholarSpider
AppPublisherURL=https://github.com/thekulu/scholarspider
DefaultDirName={localappdata}\Programs\ScholarSpider
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
Compression=lzma2
SolidCompression=yes
OutputBaseFilename=ScholarSpider-Setup
SetupIconFile={#Payload}\web\static\scholarspider.ico
UninstallDisplayIcon={app}\ScholarSpider.exe
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\ScholarSpider"; Filename: "{app}\ScholarSpider.exe"; WorkingDir: "{app}"

[Run]
Filename: "{app}\ScholarSpider.exe"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,ScholarSpider}"; Flags: nowait postinstall skipifsilent
