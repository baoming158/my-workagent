; installer.nsi - MiniAgentWorkbench per-user installer (no admin / UAC required)
; Compiled with backend/nsis/nsis-3.11/makensis.exe
;
; Notes:
;  1. RequestExecutionLevel user + SetShellVarContext user
;     -> installs to user-writable dir; default %LOCALAPPDATA%\Programs\MiniAgentWorkbench,
;     user may browse to any writable directory on install (MUI_PAGE_DIRECTORY).
;  2. The whole PyInstaller one-folder output is copied (MiniAgentWorkbench.exe + _internal/),
;     preserving structure. frontend/index.html and .env.example are already bundled in _internal
;     by the spec and auto-located at runtime.
;  3. On first launch, launcher.py auto-generates .env (Mock demo mode); user fills in real Key
;     to activate LLM. The real API Key is NEVER packaged into Setup.exe.
;  4. The tray launcher runs inside the user session (screenshot / launch DingTalk need desktop
;     session), so it is NOT a Windows service.

!define APPNAME "MiniAgentWorkbench"
!define APPVERSION "1.1.1"
!define PUBLISHER "MiniAgent"

Name "${APPNAME}"
OutFile "Setup.exe"
; Default install path resolves in .onInit below (after SetShellVarContext current
; is set so $LOCALAPPDATA expands to the current user, not system profile).
InstallDir "$PROGRAMFILES\${APPNAME}"
InstallDirRegKey HKCU "Software\${APPNAME}" "InstallDir"
RequestExecutionLevel user

VIProductVersion "1.1.1.0"
VIAddVersionKey "ProductName" "${APPNAME}"
VIAddVersionKey "CompanyName" "${PUBLISHER}"
VIAddVersionKey "FileVersion" "1.1.1"
VIAddVersionKey "ProductVersion" "1.1.1"
VIAddVersionKey "FileDescription" "${APPNAME} Installer"

!include "MUI2.nsh"
!define MUI_ABORTWARNING
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!define MUI_FINISHPAGE_RUN "$INSTDIR\MiniAgentWorkbench.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Launch MiniAgentWorkbench after installation (main window)"
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

; ====== onInit: compute InstallDir with correct user context ======
Function .onInit
  ; Force current-user shell context BEFORE expanding $LOCALAPPDATA. Without this,
  ; $LOCALAPPDATA in a RequestExecutionLevel=user installer would still expand to the
  ; system profile path, pushing the default dir to a non-existent/wrong location.
  SetShellVarContext current
  ; Prefer last-installed path (HKCU registry) so re-installs keep continuity.
  ReadRegStr $0 HKCU "Software\${APPNAME}" "InstallDir"
  ${If} $0 != ""
    StrCpy $INSTDIR $0
  ${Else}
    ; Fresh install: default to per-user Programs (no admin, always writable).
    StrCpy $INSTDIR "$LOCALAPPDATA\Programs\${APPNAME}"
  ${EndIf}
FunctionEnd

Section "-PreInstall" SEC_PRE
  ; Persist final INSTDIR to registry for next install (continuity)
  SetShellVarContext current
  WriteRegStr HKCU "Software\${APPNAME}" "InstallDir" "$INSTDIR"
SectionEnd

Section "Main" SEC01
  SetShellVarContext current
  SetOutPath "$INSTDIR"
  ; Copy entire PyInstaller one-folder output (exe + _internal), structure preserved
  File /r "D:\git_work\my-workagent\agent-scaffold\backend\dist\MiniAgentWorkbench\*.*"

  ; Shortcuts: Desktop + Start Menu
  CreateDirectory "$SMPROGRAMS\${APPNAME}"
  CreateShortCut "$DESKTOP\${APPNAME}.lnk" "$INSTDIR\MiniAgentWorkbench.exe" "" "$INSTDIR\MiniAgentWorkbench.exe" 0
  CreateShortCut "$SMPROGRAMS\${APPNAME}\${APPNAME}.lnk" "$INSTDIR\MiniAgentWorkbench.exe" "" "$INSTDIR\MiniAgentWorkbench.exe" 0
  CreateShortCut "$SMPROGRAMS\${APPNAME}\Uninstall ${APPNAME}.lnk" "$INSTDIR\Uninstall.exe"

  ; Uninstaller + HKCU uninstall registry (per-user, no admin needed)
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPNAME}" "DisplayName" "${APPNAME}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPNAME}" "UninstallString" "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPNAME}" "DisplayVersion" "${APPVERSION}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPNAME}" "Publisher" "${PUBLISHER}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPNAME}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPNAME}" "NoModify" "1"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPNAME}" "NoRepair" "1"
SectionEnd

Section "Uninstall"
  Delete "$INSTDIR\MiniAgentWorkbench.exe"
  Delete "$INSTDIR\Uninstall.exe"
  Delete "$INSTDIR\.env.example"
  RMDir /r "$INSTDIR\_internal"
  RMDir /r "$INSTDIR"

  Delete "$DESKTOP\${APPNAME}.lnk"
  RMDir /r "$SMPROGRAMS\${APPNAME}"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPNAME}"
SectionEnd
