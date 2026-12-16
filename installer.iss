; 영상 다운로드 로더 설치 프로그램 (Inno Setup 6)
; build_exe.py --installer 가 ISCC로 컴파일한다:  ISCC /DAppVersion=2.6.0 /DSourceDir=dist\onedir\영상다운로드로더 installer.iss
; - 사용자 계정에만 설치(관리자 권한 묻지 않음): %LOCALAPPDATA%\Programs\VideoDownloader
; - 시작 메뉴·바탕화면 바로가기, 프로그램 제거(설정 > 앱)에 등록
; - videodl:// (브라우저 연동에서 꺼진 앱 켜기) 등록, 제거할 때 지움
; - 사용자 설정·기록(%USERPROFILE%\.video-downloader)은 지우지 않는다
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "dist\onedir\영상다운로드로더"
#endif
#define AppName "영상 다운로드 로더"
#define AppExe "영상다운로드로더.exe"

[Setup]
AppId={{B6C4E7E2-8F0B-4C55-9B33-5A1E2F0C9D41}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=video-downloader
VersionInfoVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\VideoDownloader
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
DisableReadyPage=yes
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=video-downloader-setup
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
ShowLanguageDialog=no

[Languages]
#if FileExists(AddBackslash(CompilerPath) + "Languages\Korean.isl")
Name: "ko"; MessagesFile: "compiler:Languages\Korean.isl"
#else
Name: "en"; MessagesFile: "compiler:Default.isl"
#endif

[Tasks]
Name: "desktopicon"; Description: "바탕화면에 바로가기 만들기"; GroupDescription: "바로가기:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; 업데이트 때 옛 버전의 내부 파일이 섞이지 않게 (_internal은 PyInstaller 6 onedir)
Type: filesandordirs; Name: "{app}\_internal"

[INI]
; 프로그램이 '설치형'으로 동작하게 하는 표시 (업데이트를 설치 프로그램으로 받음)
Filename: "{app}\install.ini"; Section: "install"; Key: "type"; String: "setup"
Filename: "{app}\install.ini"; Section: "install"; Key: "version"; String: "{#AppVersion}"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Classes\videodl"; ValueType: string; ValueName: ""; ValueData: "URL:{#AppName}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\videodl"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\videodl\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExe}"" ""%1"""

[Run]
Filename: "{app}\{#AppExe}"; Description: "{#AppName} 실행"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{app}\install.ini"
