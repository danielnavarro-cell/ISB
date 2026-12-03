# IMPULSO — versión local consolidada

Prototipo experimental de revisión ECG de una derivación. No constituye diagnóstico clínico ni sustituye un ECG de 12 derivaciones o triaje. Predicciones N/S/V/F experimentales; rendimiento limitado en S y F.

## Estado del software

- Importación OpenSignals TXT/CSV y análisis del registro completo.
- Visualización morfológica P1 separada de detección XQRS y del preprocesamiento original del clasificador.
- Caracterización RR y frecuencia cardíaca a partir de candidatos automáticos; SD de RR sin depuración no equivale a HRV clínica.
- XGBoost de 29 características: entrega P2 y modelo verificados por SHA-256; extractor y modelo sin modificaciones. Ruta original de clasificación a 360 Hz, mV, notch 60 Hz y Butterworth 0,5–40 Hz; DWT db4 nivel 4.
- Adaptador BITalino experimental: requiere perfiles privados acreditados por hash, sensor/revisión, alimentación y montaje. No se incluyen perfiles ni ECG privados en este repositorio. No se presume equivalencia exacta de DII torácica con MLII.
- Exploración ECG, RR, cobertura, distribución N/S/V/F y secuencias candidatas. Cobertura y distribución no son exactitud ni confianza.
- Temas claro/oscuro, fuentes Inter/Manrope redistribuidas con sus licencias, PDF de impresión y QR de acceso a la aplicación.
- Autenticación y autorización por propietario, historial cifrado y descarga del mismo PDF almacenado. Los informes históricos no se recalculan.
- Correo temporalmente suspendido: la configuración SMTP heredada no lo activa. No se necesitan credenciales de correo.
- HealthyPi oculto por defecto; lector y pruebas históricas conservados. RF archivado, sin uso en el flujo activo.

## Instalación local

Desde `PROYECTO`, con Python 3.13:

```powershell
py -3.13 -m venv .venv
& ./.venv/Scripts/python.exe -m pip install -r requirements-deploy.txt
```

La receta histórica RF/Flask se conserva como `Software_/requirements-legacy.txt`. No es la receta predeterminada de la aplicación. Las pruebas adicionales usan `requirements-compartir.txt` y los recursos opcionales descritos en sus módulos; las pruebas de correo corresponden a una función suspendida.

## Ejecución

```powershell
& ./.venv/Scripts/python.exe -B -m streamlit run Software_/app.py --server.address=127.0.0.1
```

Alternativamente, desde la raíz del repositorio: `python -m streamlit run PROYECTO/Software_/app.py`. La configuración del tema está disponible en ambas carpetas de arranque. El archivo principal es **`PROYECTO/Software_/app.py`**.

Para crear una cuenta de desarrollo local, utilizar el comando existente `Software_/workflow_runtime.py --create-demo-user <usuario>`. La contraseña se solicita localmente y nunca se incorpora al repositorio. El modo demo local requiere autenticación y está destinado a datos de prueba; no representa una configuración asistencial.

El lanzador `Iniciar_IMPULSO_Local.ps1` conserva la preparación local BITalino y mantiene HealthyPi oculto. Los TXT originales y `config_local/bitalino_profiles.json` se suministran de forma privada, fuera de Git; nunca se regeneran confirmaciones físicas a partir del nombre del archivo.

## Configuración del servidor

Las identidades, secretos OIDC, clave de cifrado y almacenamiento persistente se configuran exclusivamente fuera del repositorio. La demostración pública debe restringirse a señal sintética o referencias públicas autorizadas mediante `IMPULSO_PUBLIC_DEMO_ONLY=true`; no publicar una demo con cargas reales ni acceso USB. Mantener la URL existente de IMPULSO en la configuración privada `public_url`/`IMPULSO_PUBLIC_URL`; el QR no incorpora resultados ni permisos de historial.

Los assets MIT-BIH incluidos son referencias públicas desidentificadas, con procedencia en `ml_assets/provenance.json`. MIT-BIH 101 se usa como referencia DS1 de entrenamiento, no como prueba independiente. Los resultados DS2 existentes son archivos congelados, no una nueva evaluación ni un ajuste del modelo.

No se modifica en esta actualización la configuración de Render ni se acredita un despliegue remoto por las pruebas locales. Configurar allí autenticación, persistencia y secretos antes de admitir datos personales.

## Pruebas del flujo activo

Desde `PROYECTO/Software_`:

```powershell
& ../.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider tests/test_local_closure_ui.py tests/test_pdf_layout.py tests/test_classification_presentation.py tests/test_ui_cleanup.py tests/test_professional_ui.py tests/test_public_demo.py
```

Las pruebas usan identidades ficticias, temporales aislados y referencias públicas; no enviar correo ni abrir hardware real. Conservar fuera de Git datos ECG, perfiles, resultados, bases SQLite, claves, entornos y cachés.
