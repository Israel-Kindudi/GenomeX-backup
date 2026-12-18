:: local/install_service.bat
:: Install MT5 bridge as Windows service using NSSM
@echo off
nssm install MT5Bridge "C:\Python311\python.exe" "C:\quant\local\mt5_bridge.py" "C:\quant\local\config.yaml"
nssm set MT5Bridge AppDirectory "C:\quant\local"
nssm set MT5Bridge AppStdout "C:\quant\local\bridge.log"
nssm set MT5Bridge AppStderr "C:\quant\local\bridge.err.log"
nssm set MT5Bridge Start SERVICE_AUTO_START
nssm start MT5Bridge
echo Service installed and started.