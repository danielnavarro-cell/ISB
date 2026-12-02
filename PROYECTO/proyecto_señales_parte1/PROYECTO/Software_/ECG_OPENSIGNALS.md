# ECG de BITalino desde OpenSignals

1. En OpenSignals habilita el canal físico al que está conectado tu sensor ECG y asigna el sensor correcto. La aplicación no presupone A2: confirma tu equipo.
2. Exporta como TXT original de OpenSignals, con encabezado y valores digitales sin convertir, de un único dispositivo. Conserva las líneas que empiezan por #.
3. Desde la carpeta raíz del proyecto ejecuta `.\.venv\Scripts\python.exe Software_\server.py` y abre http://127.0.0.1:5000.
4. Selecciona el TXT y el canal (o detección automática si el encabezado identifica un único ECG). La frecuencia se obtiene del archivo.
5. Elige inicio y duración del tramo (5–60 s). La amplitud se muestra en cuentas ADC; no son mV. Si el tramo final es más corto se informa su duración real; se necesitan al menos 5 s.
6. Usa 50 o 60 Hz según la red de adquisición. Si R apunta hacia abajo, activa invertir señal y vuelve a analizar. Esto no sustituye la revisión de artefactos.

BITalino admite 1, 10, 100 y 1000 Hz. Este analizador requiere al menos 100 Hz; para nuevas adquisiciones ECG usa 1000 Hz. El notch se omite si está en o sobre Nyquist; no corrige aliasing ya presente. El pasa-banda es 0.5–40 Hz con filtrado de fase cero por ventanas, no en tiempo real.

También se admite CSV de una sola columna de amplitudes, con o sin encabezado. Indica su frecuencia real. No exportes el contador de secuencia como amplitud. CSV de varias columnas requiere escoger/exportar previamente solo ECG.

Instala las dependencias del proyecto antes de ejecutar. La interfaz usa Chart.js y fuentes desde internet. El servidor escucha solamente en este equipo; los archivos se procesan en memoria y no se guardan. Límite por archivo: 32 MB.

El detector busca picos positivos y la clasificación usa desviación RR respecto a la media global. No valida calidad de contacto, no identifica tipos de arritmia y puede confundir ruido con latidos. SDNN incluye todos los RR sin corrección de artefactos ni exclusión de ectopias y no es una estimación clínica de HRV. MIT-BIH conserva su comparación con anotaciones; esta comparación no valida automáticamente los registros propios.

Fuentes técnicas:
- https://support.pluxbiosignals.com/knowledge-base/opensignals-sensor-file-specifications-txt-format/
- https://support.pluxbiosignals.com/knowledge-base/what-are-the-sampling-rate-options-for-bitalino-devices/
- https://github.com/BITalinoWorld/python-api

No se incorpora conexión directa al hardware: el flujo usa el TXT que exportas desde OpenSignals.

Entorno de verificación: Python 3.13.14, Flask 3.1.3, NumPy 2.5.4, SciPy 1.18.1, pandas 3.1.1, WFDB 4.3.1 y pytest 9.2.0. Se instalaron en .venv; requirements.txt conserva las versiones originales del proyecto.
