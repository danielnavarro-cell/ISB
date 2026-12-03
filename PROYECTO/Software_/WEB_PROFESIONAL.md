# Acceso profesional web de investigación

La demostración particular sigue siendo pública, sin acceso al repositorio de
evaluaciones. El acceso profesional conserva Google OIDC y exige correo
verificado incluido en `impulso.professional_emails`. No se cambia OAuth.

## Alcance habilitado

- Nueva evaluación con identidad administrativa **Persona Ficticia, 30 años
  ficticios**, sin nombre, edad ni correo de una persona real.
- Autorización explícita del operador: solo señales sintéticas o investigación
  anonimizada con permiso para procesar. No cargar ECG personales identificables.
- TXT OpenSignals anonimizado o CSV numérico: análisis retrospectivo completo,
  resultados, clasificación experimental cuando exista perfil compatible y PDF.
- Historial temporal cifrado con Fernet y consultas obligatorias por propietario.
  La sesión OIDC actual y su autorización se comprueban antes de leer, guardar,
  procesar, exportar o finalizar; un token de otra identidad no es válido.
- Directorio temporal propio por proceso/clave, separado de `private_dir` y del
  historial local. Caducidad lógica de 24 horas, con purga al abrir el repositorio;
  puede perderse al reiniciar. Esto **no es almacenamiento clínico persistente**
  ni una garantía de borrado físico del disco. Descargar el PDF necesario.
- SMTP permanece suspendido; hardware USB remoto permanece deshabilitado.

La versión local conserva su repositorio y formulario habituales. El marcador
`cloud_demo.flag` del paquete público mantiene la frontera de seguridad aunque
se cambien parámetros del navegador. No copiarlo al proyecto local de laboratorio.

## Configuración del servidor

Conservar los Secrets actuales de OAuth, `impulso.mode = "oidc"`,
`impulso.professional_emails`, `impulso.data_key` y `impulso.public_url`.
**No regenerar claves ni cambiar la URL.** No se necesitan nuevas dependencias.
El directorio privado local no se utiliza en esta modalidad web.

Para clasificar BITalino, los perfiles confirmados se proporcionan exclusivamente
en Secrets, bajo `impulso.bitalino_profiles`. Misma estructura que el JSON local:

```toml
[impulso.bitalino_profiles]
schema_version = 1

# Crear una tabla por huella SHA-256 del archivo ANONIMIZADO autorizado.
# [impulso.bitalino_profiles.records."<SHA256_REAL_DEL_TXT_ANONIMIZADO>"]
# sensor_reference = "ECG 011020"
# revision = "B"
# vcc = 3.3
# sensor_confirmed = true
# vcc_confirmed = true
# lead = "II"  # Solo si está confirmado para esa adquisición
# electrode_placement = "<IN+, IN− y REF documentados, sin datos personales>"
# polarity = "native"  # Solo si está confirmada
# evidence = "<procedencia de la confirmación del sensor y montaje>"
# source_origin = "recorded_ecg"
```

El ejemplo está comentado deliberadamente: no acredita ningún sensor/registro.
No publicar perfiles, claves ni Secrets en GitHub. No asociar el perfil de un
archivo original a otro hash sin acreditar que corresponde a esa adquisición.
Sin perfil válido se conserva el análisis ECG y se muestra el motivo exacto por
el que XGBoost no se ejecutó. No se infieren ganancia, montaje ni polaridad.

## TXT de investigación anonimizado

Anonimizar **localmente antes de subirlo**, en una copia autorizada; conservar el
original en el laboratorio. La aplicación no reescribe muestras ni encabezados.
El único identificador de dispositivo permitido en la raíz JSON es `ANON`.
Retirar fechas, horas, MAC, nombres, comentarios y metadatos no necesarios.
La familia de dispositivo puede ser `bitalino`; preservar frecuencia, resolución,
canal y todas las muestras. Usar también un nombre de archivo neutro.

La lista técnica de encabezados admitidos está en
`web_research.validate_anonymous_source`. Ejemplo estructural, **sin muestras**:

```text
# OpenSignals Text File Format
# {"ANON": {"device": "bitalino", "sampling rate": 1000, "channels": [2], "sensor": ["ECGBIT"], "resolution": [4, 1, 1, 1, 1, 10], "column": ["nSeq", "I1", "I2", "O1", "O2", "A2"], "convertedValues": 0}}
# EndOfHeader
```

Confirmar el nuevo hash local con `Get-FileHash -Algorithm SHA256 <copia.txt>`.
Los CSV no admiten comentarios o cabeceras personales; usar `ECG` o `amplitud`.
La validación de encabezado no demuestra anonimato de una señal fisiológica:
la autorización, desidentificación y evaluación del riesgo de reidentificación
siguen siendo responsabilidad del equipo. No utilizar datos identificables en
Community Cloud mientras falte infraestructura adecuada y autorización aplicable.

## Comprobación de esta entrega

Pruebas automatizadas con claims OIDC ficticios: autorización, revocación,
aislamiento entre propietarios, registro ficticio, rechazo de metadatos,
permisos de procesamiento limitados al contexto/hilo y regresión local.
Prueba de navegador en paquete aislado: demo sintética, profesional con TXT
sintético anonimizado, XGBoost real, ambos temas, PDF idéntico en historial y
segundo propietario sin registros ajenos. Sin OAuth real, SMTP ni USB en QA.

Después del despliegue, comprobar con la cuenta Google ya autorizada: Inicio →
Nueva evaluación → consentimiento → carga de una copia anonimizada → resultados
→ PDF → historial. La publicación del código no configura perfiles privados.
