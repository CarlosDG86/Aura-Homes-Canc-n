# Módulo de documentos compartidos (propietario ↔ inquilino)

**Estado:** especificación del 2026-12-04, por pedido del CEO. Se construye en modo simulación.
Los valores marcados **[CEO]** son propuestas que el CEO aprueba al revisar.

## 1. Qué resuelve

El propietario y su inquilino tienen un **expediente compartido por casa**: contrato, reglamento,
póliza, recibos, actas de entrega, etc. Los dos pueden subir archivos, verlos y descargarlos, desde
la web y **desde WhatsApp** (enviando el archivo o la foto al número de la plataforma).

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

## 5. WhatsApp

- Desde el **menú**, si la persona manda un **documento (PDF)** o una **foto**, el bot pregunta qué
  es: *Guardar en documentos* · *Reportar problema* · *Cancelar* (una foto puede ser cualquiera de las
  dos cosas; un PDF solo se guarda).
- *Guardar en documentos* → elige categoría (mensaje de lista) → confirma → se guarda.
- **Propietario con varias casas:** elige la casa en una lista (hasta 10). Con más de 10 se le pide
  hacerlo desde la web.
- Dentro de un reporte de mantenimiento, las fotos siguen yendo al reporte, como hoy.
- Un PDF durante un reporte se responde: «Lo puedo guardar en tus documentos al terminar el reporte».
- Nueva plantilla **`aura_documento_nuevo`** (utilidad): «{{1}} subió un documento ({{2}}) al
  expediente de {{3}}. Puedes verlo y descargarlo en la plataforma.»

## 6. Datos

Tabla nueva `shared_documents`: `property_id`, `lease_id` (el arrendamiento vigente al subir),
`account_id`, `category`, `file_name` (saneado), `stored_path`, `content_type`, `bytes`, `sha256`,
`uploaded_by_user_id`, `source` (`web` | `whatsapp`), `created_at`, `withdrawn_at`,
`withdrawn_by_user_id`, `withdrawn_reason`. Los archivos van en `UPLOAD_DIR/expedientes/{property_id}/`.
