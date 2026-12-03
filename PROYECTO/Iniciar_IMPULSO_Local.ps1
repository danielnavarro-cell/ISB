param(
    [switch]$Comprobar,
    [switch]$CorreoPrueba,
    [string]$DestinatarioAutorizado = '',
    [string]$ProfilesPath = '',
    [string]$OutputPath = ''
)
$ErrorActionPreference = 'Stop'
if ($CorreoPrueba) {
    throw 'El correo esta suspendido. Inicie IMPULSO sin -CorreoPrueba; PDF, historial y QR siguen disponibles.'
}
$projectRoot = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
if (-not $ProfilesPath) { $ProfilesPath = Join-Path $projectRoot 'config_local\bitalino_profiles.json' }
$projectPython = Join-Path $projectRoot '.venv\Scripts\python.exe'
$configurationScript = Join-Path $projectRoot 'Software_\bitalino_local_config.py'
if (-not (Test-Path -LiteralPath $projectPython)) {
    throw 'No se encontro .venv\Scripts\python.exe en este proyecto.'
}
$launchArguments = @('-B', $configurationScript, '--profiles', $ProfilesPath)
if ($Comprobar) { $launchArguments += '--check' } else { $launchArguments += '--launch' }
if ($OutputPath) { $launchArguments += @('--output', $OutputPath) }
$previousMailEnvironment = @{}
try {
    if ($CorreoPrueba) {
        if ($env:IMPULSO_MODE -and $env:IMPULSO_MODE -ne 'demo') {
            throw 'CorreoPrueba requiere el acceso local demo existente; no se sustituira una autenticacion OIDC configurada.'
        }
        # Credentials stay in the parent terminal; only the child app inherits
        # them. Never print, persist or request their values here.
        foreach ($smtpName in @('HOST','PORT','TLS_MODE','USERNAME','SENDER','PASSWORD')) {
            if (-not [Environment]::GetEnvironmentVariable('IMPULSO_SMTP_' + $smtpName, 'Process')) {
                throw ('Falta IMPULSO_SMTP_' + $smtpName + ' en ESTA terminal. No introduzca credenciales en el script.')
            }
        }
        if (-not $DestinatarioAutorizado) {
            $DestinatarioAutorizado = Read-Host 'Correo destinatario autorizado para la prueba con datos ficticios'
        }
        if ($DestinatarioAutorizado -notmatch '^[^\s,;@]+@[^\s,;@]+\.[^\s,;@]+$') {
            throw 'Indique una sola direccion destinataria valida para la prueba.'
        }
        $localMailSettings = @{
            IMPULSO_MAIL_MODE = 'smtp'
            IMPULSO_MODE = 'demo'
            IMPULSO_SMTP_ALLOWED_RECIPIENTS = $DestinatarioAutorizado.Trim()
        }
        foreach ($settingName in $localMailSettings.Keys) {
            $previousMailEnvironment[$settingName] = [Environment]::GetEnvironmentVariable($settingName, 'Process')
            [Environment]::SetEnvironmentVariable($settingName, $localMailSettings[$settingName], 'Process')
        }
        Write-Host 'Prueba SMTP local: acceso autenticado, solo evaluacion ficticia integrada y destinatario autorizado.'
        Write-Host 'En Inicio, seleccione Crear evaluacion ficticia de correo. No se enviara nada al iniciar.'
    }
    & $projectPython @launchArguments
    if ($LASTEXITCODE -ne 0) { throw 'No se pudo preparar/iniciar la configuracion local. Revise el mensaje anterior.' }
}
finally {
    foreach ($settingName in $previousMailEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($settingName, $previousMailEnvironment[$settingName], 'Process')
    }
}
