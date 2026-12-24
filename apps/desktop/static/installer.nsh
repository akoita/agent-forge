; electron-builder keeps a copy of the installer for its own updater, which this
; app does not use (ADR-062). Its uninstaller would leave that copy behind.
!macro customInstall
  Delete "$LOCALAPPDATA\${APP_INSTALLER_STORE_FILE}"
  RMDir "$LOCALAPPDATA\${APP_INSTALLER_STORE_FILE}\.."
!macroend
