Unicode true
Target amd64-unicode
RequestExecutionLevel user
!include FileFunc.nsh
Name "Sistema da Loja"
!ifdef LAUNCHER
OutFile "${PAYLOAD}/Loja.exe"
SilentInstall silent
Section
  ${GetParameters} $0
  SetOutPath "$EXEDIR"
  ExecWait '"$EXEDIR\runtime\python.exe" "$EXEDIR\app\iniciar.py" $0' $1
  SetErrorLevel $1
SectionEnd
!else
InstallDir "$LOCALAPPDATA\Programs\OverSystemLoja"
OutFile "${OUTPUT}"
SetCompressor /SOLID lzma
Page instfiles
Section
  SetOutPath "$INSTDIR"
  File /r "${PAYLOAD}/*"
  CreateShortcut "$SMPROGRAMS\Sistema da Loja.lnk" "$INSTDIR\Loja.exe"
  CreateShortcut "$DESKTOP\Sistema da Loja.lnk" "$INSTDIR\Loja.exe"
  IfSilent done
  MessageBox MB_YESNO "Sistema instalado. Abrir a loja agora?" IDNO done
  Exec '"$INSTDIR\Loja.exe"'
  done:
SectionEnd
!endif
