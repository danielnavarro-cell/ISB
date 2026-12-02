# IMPULSO — código actualizado para compartir por Drive

Extraer el ZIP en una carpeta local y abrir `Proyecto_Aritmias` en VS Code.
Este paquete es una copia portátil del código; no es un respaldo de datos,
cuentas o historiales.

## Instalación Windows

Python 3.13. Desde la carpeta extraída:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-compartir.txt
.\.venv\Scripts\python.exe Software_/workflow_runtime.py --create-demo-user operador --display "Operador local" --role profesional
.\.venv\Scripts\python.exe -m streamlit run Software_/app.py
```

El comando de creación solicita una contraseña nueva en la terminal; no hay
cuentas ni contraseñas incluidas. Genera un historial local nuevo. El correo
permanece simulado; QR solo si se configura una URL pública real. No copiar
credenciales de otra persona. No se incluyen Secrets ni perfiles de adquisición.

Usar `requirements-compartir.txt` para esta copia actual. Los requirements
históricos de Software_/ se conservan como fuentes originales y pueden tener
versiones distintas; no instalar todos indiscriminadamente. No se realizó una
instalación nueva completa de estas dependencias durante el empaquetado.

## Contenido y estado

- `Software_/`: fuentes actuales, interfaz Streamlit, Flask legado, DSP, calidad,
  reproducción, PDF, usuarios, contratos y código histórico RF inactivo.
- `Software_/tests/`: pruebas Python; algunas necesitan datos externos omitidos.
- `Software_/static/fonts/`: fuentes tipográficas y licencias.
- `Software_/ml_assets/`: solo ZIP XGBoost autorizado y referencias públicas
  MIT-BIH 101/100/200, procedencia/licencias y predicciones DS2 archivadas.
- `.streamlit/config.toml`: tema; no contiene credenciales.
- `MANIFIESTO_SHA256.json`: huellas del contenido y de los originales copiados.

XGBoost de 29 características, F/N/S/V, experimental y no aprobado para uso
clínico. Modelo original/extractor/contrato dentro de
`Software_/ml_assets/IMPULSO_XGBoost29_Entrega.zip`; el servicio verifica sus hashes
y usa el worker, sin cargar modelos arbitrarios. El nuevo entorno instala
`xgboost-cpu==3.1.3`; no necesita las carpetas runtime de la computadora de origen.
No reentrenar ni repetir DS2 para iniciar la app. El registro público 101 es DS1
de entrenamiento, no validación independiente; 100/200 usan resultados archivados.

BITalino: TXT originales completos se importan directamente. Se mantiene la
señal original y análisis ADC. El adaptador ADC→mV nominal y 1000→360 Hz está
integrado, pero clasifica solo en investigación local con perfil de adquisición
acreditado y vinculado al SHA del TXT. Faltan confirmar sensor/revisión y el
montaje aplicable; declarar DII/3,3 V no identifica por sí solo la ganancia.
No se incluyen perfiles reales ni se habilita la bandera de investigación.
HealthyPi queda oculto por defecto; se conserva su código. Cloud requiere su
paquete/marcador propios: esta es una copia local, no un despliegue Cloud.

## Pruebas sin datos privados

Ejecutar desde `Software_` para evitar módulos antiguos homónimos:

```powershell
..\.venv\Scripts\python.exe -m pytest -q tests/test_bitalino_xgboost.py -k "nominal_transfer or unconfirmed_sensor or no_double_conversion or declared_polarity or polyphase_time_mapping or profile_fields or acquisition_contract or bad_adc or polyphase_gain"
```

El paquete conserva pruebas adicionales para desarrollo; las que necesitan
`Data/`, capturas HealthyPi o resultados históricos no son ejecutables sin sus
fuentes autorizadas. No se incluyen esos datos para hacer pasar dichas pruebas.
Las comprobaciones del ZIP no equivalen a validación clínica o del hardware.

## Exclusiones

Sin `.venv`, `.git`, cachés, archivos temporales, `.env`, `secrets.toml`, tokens,
SQLite, claves de cifrado, cuentas, historiales, perfiles locales, registros ECG
propios, capturas USB, resultados experimentales, datasets descargados, modelos
RF/legados ni copias duplicadas de entregas. Los ECG públicos pequeños incluidos
son referencias acreditadas, distintos de los doce TXT propios omitidos.

Los documentos `ECG_OPENSIGNALS.md` y `DATOS_FEATURES.md` describen etapas
históricas; el código actual y este LEEME prevalecen donde difieran.

## Subir a Google Drive

Subir solamente `IMPULSO_CODIGO_ACTUAL.zip` mediante Nuevo → Subir archivo.
Compartir con las personas autorizadas. No es necesario subir la carpeta
original ni las carpetas de verificación del empaquetado.
