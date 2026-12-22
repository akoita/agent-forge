; electron-builder keeps a copy of the installer for automatic updates, which this
; app does not have. Its uninstaller would leave that copy behind.
!macro customInstall
  Delete "$LOCALAPPDATA\${APP_INSTALLER_STORE_FILE}"
  RMDir "$LOCALAPPDATA\${APP_INSTALLER_STORE_FILE}\.."
!macroend
