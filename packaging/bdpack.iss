; bdpack installer (Inno Setup 6/7). Two editions of the same program:
;   python packaging\build.py                    →  ISCC packaging\bdpack.iss
;   python packaging\build.py --edition rescue   →  ISCC /DEdition=rescue packaging\bdpack.iss
; Output: packaging\Output\bdpack-<version>-setup.exe / bdpack-rescue-<version>-setup.exe

#define AppVersion "1.1.1"
#ifndef Edition
  #define Edition "full"
#endif
#if Edition == "rescue"
  #define AppName "bdpack Rescue"
  #define AppFile "bdpack-rescue"
  #define AppGuid "{{3C9E1A6B-8D2F-4B7A-A1E5-7F4D0C2B9E61}"
#else
  #define AppName "bdpack"
  #define AppFile "bdpack"
  #define AppGuid "{{6F0B7D2E-4C1A-4E7B-9C3D-2B8E5A1F0D47}"
#endif
#define AppExe AppFile + ".exe"

[Setup]
AppId={#AppGuid}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
VersionInfoVersion={#AppVersion}
VersionInfoProductVersion={#AppVersion}
AppPublisher=bdpack
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
; per-machine (Program Files, UAC) or per-user (no admin rights) — the user chooses
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=Output
OutputBaseFilename={#AppFile}-{#AppVersion}-setup
LicenseFile=..\LICENSE
SetupIconFile=..\assets\bdpack.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
InfoBeforeFile=THIRD_PARTY.txt
CloseApplications=yes
; the wizard follows the Windows language; the choice is also the program's first language
ShowLanguageDialog=auto

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "turkish"; MessagesFile: "compiler:Languages\Turkish.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "dist\{#AppFile}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{app}\language.txt"

[Code]
// The program starts in the language chosen for the wizard (it can be changed in the
// program at any time; that choice is stored per user and wins over this file).
procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: String;
begin
  if CurStep = ssPostInstall then
  begin
    if ActiveLanguage = 'turkish' then Code := 'tr' else Code := 'en';
    SaveStringToFile(ExpandConstant('{app}\language.txt'), Code, False);
  end;
end;
