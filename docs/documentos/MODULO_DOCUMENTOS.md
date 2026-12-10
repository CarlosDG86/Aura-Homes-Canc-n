# Módulo de documentos compartidos (propietario ↔ inquilino)

**Estado:** especificación del 2026-12-04, por pedido del CEO, **ajustada por D-037 el 2026-12-08**
(WhatsApp ya no recibe documentos, foto con la cámara desde la web, conservación de 5 años) y **por
D-038 el mismo día** (cada inquilino ve solo los documentos de su contrato; la «Opción A» —el
expediente es de la casa y todo inquilino activo lo ve todo— **ya no está vigente**). Se construye en
modo simulación. Los valores marcados **[CEO]** son propuestas que el CEO aprueba al revisar.

## 1. Qué resuelve

El propietario y **cada contrato** tienen un **expediente compartido**: contrato, reglamento,
póliza, recibos, actas de entrega, etc. El propietario y el inquilino de ese contrato pueden subir
archivos, verlos y descargarlos **desde la web** (eligiendo un archivo o tomando la foto con la
cámara del teléfono). El propietario tiene además documentos **«Solo para mí»** en cada casa, que
ningún inquilino ve. **Por WhatsApp no se suben documentos** (D-037, ver §5).

## 2. Lo que NO cambia (y por qué es un módulo aparte)

Los **comprobantes fiscales** (facturas, cotizaciones, comprobantes de gasto) siguen siendo privados
del propietario. `scoping.scoped_documents` impide a propósito que el inquilino los vea, y esa
regla **no se toca**. El expediente compartido es un alcance distinto, con su propia función de
alcance; un documento fiscal nunca aparece en el expediente ni al revés.

## 3. Reglas

1. **Alcance (D-038): cada documento pertenece a un contrato o es privado del propietario.**
   - Lo que sube un **inquilino** queda en **su contrato activo** en esa casa. Sin contrato activo
     no puede subir.
   - Lo que sube el **propietario** va a donde él elija al subir: **«Para el inquilino actual»**
     (el contrato activo de esa casa; si la casa no tiene, la opción no aparece; si tiene varios
     —cuartos rentados por separado— aparece uno por inquilino) o **«Solo para mí»**. El servidor
     valida que el contrato elegido sea activo, de ESA casa y de ESA cuenta: uno de otra cuenta
     responde 404; uno terminado o de otra casa suya, un mensaje y no se guarda nada.
   - **No existe un documento «de la casa»** visible para todos los inquilinos sucesivos (el CEO
     pidió «solo sus documentos»). Para compartir el reglamento con cada inquilino nuevo, se sube a
     su contrato. Si más adelante se quiere ese alcance, es una decisión nueva.
2. **Visibilidad.**
   - El **inquilino** ve solo los documentos de **su propio contrato activo**: los que subió él y
     los que el propietario ligó a ese contrato. Nunca los de otro contrato (ni del inquilino
     anterior ni de otro inquilino activo en la misma casa) ni los «Solo para mí». Cuando su
     contrato termina deja de verlos todos, incluidos los suyos.
   - El **propietario** ve todo lo de sus casas, en tres secciones por casa: **«Inquilino
     actual»** (una por contrato activo), **«Solo para mí»** e **«Inquilinos anteriores»**
     (agrupado por contrato terminado, con el nombre del inquilino y las fechas). Lo de
     inquilinos anteriores es solo lectura y descarga; se puede retirar con motivo.
3. **Aislamiento:** cualquier intento de ver, descargar o retirar algo fuera de lo anterior responde
   **404**, idéntico a un documento que no existe.
4. **Tipos aceptados:** PDF, JPG y PNG, detectados por bytes (se reutiliza `docstore`). [CEO] Word,
   Excel y ZIP siguen fuera por riesgo de macros. Tope de 5 MB por archivo. **Tope de documentos (CEO,
   2026-12-09): 100 activos por contrato, y otros 100 «Solo para mí» por casa.** Cada expediente
   cuenta aparte: lo de un contrato no cuenta para otro ni para lo privado, y al revés. Los
   retirados no cuentan. Así un inquilino no puede deducir, subiendo hasta el rechazo, cuántos
   documentos ajenos hay en la casa (M1 de QA), y uno nuevo no se queda sin lugar por los de
   inquilinos anteriores. El límite se comprueba también dentro de la transacción, así que
   subidas simultáneas no lo rebasan. Se cambia con `SHARED_DOCS_MAX_PER_EXPEDIENTE`.
5. **Siempre se descarga como `attachment`**, nunca se abre dentro de la plataforma (regla de
   `docstore`).
6. **Nada se borra como registro.** Quien subió un documento puede **retirarlo** con un motivo: deja
   de mostrarse, la fila queda con quién, cuándo y por qué. [CEO] El propietario puede retirar
   cualquiera de su casa; el inquilino solo los suyos.
7. **Categorías** [CEO]: Contrato · Identificación · Póliza o seguro · Recibo de pago ·
   Reglamento · Acta de entrega · Otro.
8. **Aviso a la otra parte:** cuando uno sube, al otro le llega un aviso (en la web y, si tiene
   WhatsApp vinculado, por plantilla). Lo que sube el inquilino avisa al propietario; lo que el
   propietario liga a un contrato avisa **solo al inquilino de ese contrato**; «Solo para mí» no
   avisa a nadie.
9. **Planes:** es una función manual: está **en todos los planes**. Un límite de plan nunca bloquea
   leer ni descargar.
10. **Simulación:** las mismas reglas de D-016. En `mock`, una «Identificación» es un archivo de prueba;
    con datos reales este módulo guarda **datos personales sensibles** (INE, comprobantes) y requiere
    el visto bueno de Legal.

## 4. Web

- **Inquilino:** «Documentos» en su menú. Ve la lista de **su contrato** (categoría, nombre, quién lo
  subió, fecha), descarga y sube.
- **Propietario:** «Documentos» en su menú. Ve cada casa con sus tres secciones (§3.2), descarga y
  retira con motivo. Puede ver los retirados (sin descargarlos si ya no hay bytes). **Para subir
  elige primero la casa** (si tiene una sola, ya viene elegida); el formulario lleva la casa fija y
  un campo obligatorio **«¿Para quién es?»**: «Para el inquilino actual (nombre)» o «Solo para mí».
- **Dos formas de subir** (D-037, 2026-12-08), en **dos formularios separados**:
  *Elegir archivo* (PDF, JPG o PNG) y *Tomar foto* (`accept="image/*" capture="environment"`: en
  el teléfono abre la cámara trasera; en un ordenador es un selector normal). Es HTML puro, sin
  JavaScript. El servidor no cambia: acepta solo PDF/JPG/PNG **por contenido** (`docstore`), así
  que una foto JPEG de la cámara pasa, sin EXIF ni GPS, y un HEIC o WEBP se rechaza con mensaje.
- **Un archivo por subida.** Cada formulario manda uno. Si una petición trae dos (armada a mano o
  un navegador que junte los campos), **no se guarda ninguno** y se responde «Sube un archivo a la
  vez». Sin archivo: «Elige un archivo o toma una foto».

## 5. WhatsApp — no se hace, D-037

**Por WhatsApp no se suben documentos** (D-037, 2026-12-08). El flujo que existía (guardar →
categoría → confirmar, con selector de casa del propietario) se retiró del código.

- Un **documento** (PDF o cualquier otro), del inquilino o del propietario, en cualquier punto de la
  conversación: **no se descarga, no se guarda y no se deja en espera**. El bot responde que los
  documentos van en la plataforma y da el enlace a «Documentos» de su rol
  (`/inquilino/documentos` o `/owner/documentos`) con la URL completa si `PUBLIC_BASE_URL` está
  configurada; si no, la ruta en palabras («entra a la plataforma → Documentos»). Si había un
  reporte en curso, sigue donde iba.
- Una **foto fuera de un reporte** tampoco se guarda: se responde con el enlace y se ofrece
  *Reportar problema* (puede ser un problema de la casa); la persona la vuelve a mandar dentro del
  reporte. Si el pie de foto delata una emergencia, el reporte arranca directo, como antes.
- **Dentro de un reporte**, las fotos siguen yendo al reporte, igual que siempre (incluida la
  emergencia).
- La plantilla **`aura_documento_nuevo`** se queda: avisa a la otra parte cuando alguien sube un
  documento **desde la web**.
- El aviso corto de privacidad antes de la primera foto está en `docs/whatsapp/FASE_B_AGENTE.md` §5.

## 6. Datos

Tabla nueva `shared_documents`: `property_id`, `lease_id` (el contrato al que pertenece; vacío en
los privados), `scope` (`contrato` | `privado_propietario`, D-038), `account_id`, `category`, `file_name` (saneado), `stored_path`, `content_type`, `bytes`, `sha256`,
`uploaded_by_user_id`, `source` (`web` | `whatsapp`; desde D-037 solo se escribe `web`, `whatsapp`
queda en filas anteriores), `created_at`, `withdrawn_at`, `withdrawn_by_user_id`,
`withdrawn_reason`. Los archivos van en `UPLOAD_DIR/expedientes/{property_id}/`.

**Migración de las filas anteriores a D-038** (`migrate._clasificar_documentos`, en cada arranque,
solo filas con `scope` vacío, idempotente, una línea en la bitácora `shared_document.alcance_d038`):

- Subido por un **inquilino** → su contrato más reciente en esa casa y cuenta. Sin contrato ahí →
  privado.
- Subido por el **propietario** → el contrato que estaba activo en la casa al subir. La evidencia es
  el `lease_id` que la plataforma escribió en ese momento; se acepta solo si es de esa casa, las
  fechas no lo contradicen y **ningún otro contrato de la casa pudo estar activo a la vez** (un
  contrato terminado sin fecha real de término pudo estarlo). Sin `lease_id` → privado.
- Cualquier duda (cuenta cruzada, casa o autor inexistente, contrato de otra casa) →
  **`privado_propietario`**, lo más restrictivo: nadie pierde datos (el propietario lo sigue
  viendo) y ningún inquilino ve algo que quizá no era suyo. Nunca se inventa una fecha.

## 7. Conservación (D-037) — `app/conservacion.py`

**5 años contados desde que TERMINA el contrato.** Pasado el plazo se borran **los bytes** y se
conserva **la fila**, retirada con `withdrawn_reason = «conservación vencida (D-037)»`,
`withdrawn_at` = fecha de la purga y `withdrawn_by_user_id` vacío (la pantalla dice «por la
plataforma»). Nunca se borra la fila.

| Documento | Plazo |
|---|---|
| **Ligado a un contrato** (lo haya subido el inquilino o el propietario) | 5 años desde el fin del contrato **más reciente del inquilino de ese contrato en esa casa** (renovaciones incluidas; con uno vigente ahí, nunca) |
| **«Solo para mí»** (privado del propietario) | **No se purga automáticamente** (D-038): no hay contrato del que contar |
| Sin clasificar o con un contrato que no cuadra | Nada |

- **Fin de un contrato** (CEO, 2026-12-08): la más tardía entre la fecha pactada (`end_date`) y la
  real de término (`terminated_at`, que registra «Terminar»). Un contrato **aún vigente**, o
  terminado sin ninguna fecha, no dispara nada. D-038: a los contratos terminados antes de existir
  `terminated_at` **no se les rellena la fecha desde la bitácora**; sus documentos se conservan
  hasta que el propietario capture la fecha a mano. «Hoy» es la fecha de Cancún; el aniversario es el
  primer día en que se purga.
- El contrato de referencia tiene que ser de la misma casa y cuenta; si no, no dispara nada.
- Si el archivo no se puede borrar, la fila **no** se marca: se anota el error y se reintenta en
  el siguiente arranque.
- Corre al **arrancar** (`main.on_startup`), junto a la purga de WhatsApp: idempotente, y una falla
  se registra sin tumbar el arranque. **Con datos reales está apagada** hasta que el abogado
  confirme el plazo (`CONSERVACION_PURGA_ACTIVA`): solo hace un conteo en seco, en el log y en la
  bitácora (`conservacion.conteo`). En simulación purga solo si la base que se abre de verdad es
  `platform-mock.db`; si `DATA_MODE=mock` apuntara a `platform.db`, nunca purga (ni con la
  variable), y con cualquier otra base se comporta como con datos reales. Cada purga queda en la bitácora (`audit`,
  `conservacion.purga`).
- Las fotos de los tickets siguen la misma regla (criterio en `FASE_B_AGENTE.md` §5 y en el
  docstring de `conservacion.py`).
- **No toca comprobantes fiscales** (`documents`): su conservación es D-026, abierta.
- El plazo de 5 años **lo debe confirmar el abogado** (obligación fiscal y prescripción en Quintana
  Roo). La regla de 90 días sin contrato (D-037 punto 3) no aplica hoy: el expediente solo tiene
  inquilinos con contrato.
