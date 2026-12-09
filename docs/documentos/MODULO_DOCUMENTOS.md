# Módulo de documentos compartidos (propietario ↔ inquilino)

**Estado:** especificación del 2026-12-04, por pedido del CEO, **ajustada por D-037 el 2026-12-08**
(WhatsApp ya no recibe documentos, foto con la cámara desde la web, conservación de 5 años). Se
construye en modo simulación. Los valores marcados **[CEO]** son propuestas que el CEO aprueba al
revisar.

## 1. Qué resuelve

El propietario y su inquilino tienen un **expediente compartido por casa**: contrato, reglamento,
póliza, recibos, actas de entrega, etc. Los dos pueden subir archivos, verlos y descargarlos **desde
la web** (eligiendo un archivo o tomando la foto con la cámara del teléfono). **Por WhatsApp no se
suben documentos** (D-037, ver §5).

## 2. Lo que NO cambia (y por qué es un módulo aparte)

Los **comprobantes fiscales** (facturas, cotizaciones, comprobantes de gasto) siguen siendo privados
del propietario. `scoping.scoped_documents` impide a propósito que el inquilino los vea, y esa
regla **no se toca**. El expediente compartido es un alcance distinto, con su propia función de
alcance; un documento fiscal nunca aparece en el expediente ni al revés.

## 3. Reglas

1. **Alcance:** el expediente es **de la casa**. Lo ven el propietario de la casa y el inquilino con
   **arrendamiento activo** en ella. [CEO] Cuando el arrendamiento termina, el ex inquilino deja
   de verlo; el propietario lo conserva.
2. **Todo lo del expediente es visible para ambas partes.** No hay documentos «ocultos» aquí; lo
   privado del propietario ya vive en el área fiscal.
3. **Aislamiento:** un documento de otra casa o de otra cuenta responde **404**, idéntico a uno que no
   existe.
4. **Tipos aceptados:** PDF, JPG y PNG, detectados por bytes (se reutiliza `docstore`). [CEO] Word,
   Excel y ZIP siguen fuera por riesgo de macros. Tope de 5 MB por archivo; [CEO] 100 documentos
   por casa.
5. **Siempre se descarga como `attachment`**, nunca se abre dentro de la plataforma (regla de
   `docstore`).
6. **Nada se borra como registro.** Quien subió un documento puede **retirarlo** con un motivo: deja
   de mostrarse, la fila queda con quién, cuándo y por qué. [CEO] El propietario puede retirar
   cualquiera de su casa; el inquilino solo los suyos.
7. **Categorías** [CEO]: Contrato · Identificación · Póliza o seguro · Recibo de pago ·
   Reglamento · Acta de entrega · Otro.
8. **Aviso a la otra parte:** cuando uno sube, al otro le llega un aviso (en la web y, si tiene
   WhatsApp vinculado, por plantilla).
9. **Planes:** es una función manual: está **en todos los planes**. Un límite de plan nunca bloquea
   leer ni descargar.
10. **Simulación:** las mismas reglas de D-016. En `mock`, una «Identificación» es un archivo de prueba;
    con datos reales este módulo guarda **datos personales sensibles** (INE, comprobantes) y requiere
    el visto bueno de Legal.

## 4. Web

- **Inquilino:** «Documentos» en su menú. Ve la lista de su casa (categoría, nombre, quién lo subió,
  fecha), descarga y sube.
- **Propietario:** «Documentos» en su menú. Elige la casa (filtro), ve la lista, descarga, sube y
  retira con motivo. Puede ver los retirados (sin descargarlos si ya no hay bytes).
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

Tabla nueva `shared_documents`: `property_id`, `lease_id` (el arrendamiento vigente al subir),
`account_id`, `category`, `file_name` (saneado), `stored_path`, `content_type`, `bytes`, `sha256`,
`uploaded_by_user_id`, `source` (`web` | `whatsapp`; desde D-037 solo se escribe `web`, `whatsapp`
queda en filas anteriores), `created_at`, `withdrawn_at`, `withdrawn_by_user_id`,
`withdrawn_reason`. Los archivos van en `UPLOAD_DIR/expedientes/{property_id}/`.

## 7. Conservación (D-037) — `app/conservacion.py`

**5 años contados desde que TERMINA el contrato.** Pasado el plazo se borran **los bytes** y se
conserva **la fila**, retirada con `withdrawn_reason = «conservación vencida (D-037)»`,
`withdrawn_at` = fecha de la purga y `withdrawn_by_user_id` vacío (la pantalla dice «por la
plataforma»). Nunca se borra la fila.

| Documento | Plazo |
|---|---|
| Subido por el **inquilino** | 5 años desde el fin de su contrato **más reciente en esa casa** (renovaciones incluidas; con uno vigente ahí, nunca) |
| Subido por el **propietario**, ligado a un contrato de esa casa | Igual, con el inquilino de ese contrato |
| Subido por el **propietario**, **sin contrato de referencia** | **No se purga automáticamente.** Abierto: depende de la Opción A/B (qué ve un inquilino nuevo del expediente), que el CEO aún no decide |

- **Fin de un contrato** (CEO, 2026-12-08): la más tardía entre la fecha pactada (`end_date`) y la
  real de término (`terminated_at`, que registra «Terminar»). Un contrato **aún vigente**, o
  terminado sin ninguna fecha, no dispara nada. «Hoy» es la fecha de Cancún; el aniversario es el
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
