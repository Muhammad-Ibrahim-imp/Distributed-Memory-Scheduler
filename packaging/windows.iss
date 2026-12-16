#ifndef AppBuildDir
  #define AppBuildDir "..\dist\MARS"
#endif

[Setup]
AppId=DistributedMemorySchedulerMatrix
AppName=MARS
AppVersion=1.0
DefaultDirName={autopf}\MARS
DefaultGroupName=MARS
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=MARS-Setup
SetupIconFile=dsm-matrix.ico
UninstallDisplayIcon={app}\MARS.exe
WizardStyle=modern
WizardImageFile=mars-wizard.bmp

[Files]
Source: "{#AppBuildDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\MARS"; Filename: "{app}\MARS.exe"

[Run]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""MARS LAN"" dir=in action=allow protocol=TCP localport=8443 profile=private remoteip=LocalSubnet program=""{app}\MARS.exe"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""MARS Pairing"" dir=in action=allow protocol=TCP localport=8444 profile=private remoteip=LocalSubnet program=""{app}\MARS.exe"""; Flags: runhidden

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""MARS LAN"" program=""{app}\MARS.exe"""; Flags: runhidden; RunOnceId: MARSLANFirewall
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""MARS Pairing"" program=""{app}\MARS.exe"""; Flags: runhidden; RunOnceId: MARSPairingFirewall
