# Desarrollo — Reporte de estado

**Fecha:** 2026-12-04
**Periodo:** a pedido (módulo de documentos compartidos)
**Archivo en Drive:** Aura/Reports/Desarrollo/2026-12-04.md

## 1. Resumen (3 líneas)
Estado: **en tiempo**. El expediente compartido entre propietario e inquilino ya funciona en la web y en WhatsApp, en modo simulación, según `docs/documentos/MODULO_DOCUMENTOS.md`.
Pruebas: **1146 de 1146 pasan en 19 suites**. Antes de empezar eran 1016 en 18 suites. La suite nueva `test_documentos.py` aporta 128 comprobaciones y hay 2 más en `test_whatsapp.py`.
No hay nada confirmado ni publicado. `platform.db` (los datos reales) no se tocó. Quedan **seis decisiones [CEO]** por aprobar (sección 5).

## 2. Terminado
- **Tabla nueva `shared_documents`** con los campos de §6 de la especificación.
  - Se crea sola al arrancar (`create_all`); no hace falta migración.
  - Los comprobantes fiscales (`documents`) y su función de alcance `scoped_documents` **no cambiaron**. El inquilino sigue sin ver ningún comprobante fiscal, y una prueba lo comprueba.
- **Alcance nuevo en `scoping.py`:** `scoped_shared_documents` y `get_scoped_shared_document_or_404`.
  - Se resuelve por la cadena documento → casa → `scoped_properties`. Lo ve el propietario de la casa y el inquilino con arrendamiento **activo**.
  - Además se exige que la cuenta del documento coincida con la de la casa.
  - Un documento ajeno y uno inexistente responden el mismo 404.
- **Almacenamiento** en `UPLOAD_DIR/expedientes/{casa}/`, reutilizando `docstore`. Las reglas:
  - El tipo se detecta por bytes y solo se aceptan PDF, JPG y PNG. El XML se rechaza.
  - Hasta 5 MB por archivo y 100 documentos activos por casa.
  - El archivo se guarda con un nombre al azar (uuid) y con su sha256.
  - La descarga siempre es `attachment`, con `nosniff` y `sandbox`.
  - El nombre que se muestra lleva la extensión del tipo real: un «contrato.exe» que en realidad es PDF se muestra como «contrato.exe.pdf».
- **Pantallas web «Documentos»**, enlazadas en el menú:
  - **Inquilino:** lista de su casa, subir con categoría, descargar y retirar lo suyo con motivo.
  - **Propietario:** filtro por casa, subir, descargar, retirar cualquier documento de su casa con motivo, y ver los retirados con quién, cuándo y por qué.
  - Retirar deja la fila y borra los bytes. Se audita cada subida, descarga y retiro.
- **Aviso a la otra parte** cuando alguien sube un documento:
  - Llega un mensaje «Documento nuevo» a su bandeja.
  - Si tiene WhatsApp vinculado, recibe además la plantilla nueva `aura_documento_nuevo`.
  - Un fallo del aviso nunca impide la subida; hay prueba de ello.
- **WhatsApp:**
  - **Foto en el menú:** el bot pregunta qué hacer, con los botones «Guardar documento», «Reportar problema» y «Cancelar».
  - **PDF en el menú:** solo «Guardar documento» y «Cancelar».
  - Después de «Guardar documento» vienen la lista de categorías, la confirmación y el guardado con `source=whatsapp`.
  - **Propietario con varias casas:** recibe una lista para elegir (hasta 10). Con una sola casa se elige sola; con más de 10, se le pide usar la web.
  - **Durante un reporte:** las fotos siguen yendo al reporte. A un PDF se le responde «Lo puedo guardar en tus documentos al terminar el reporte».
  - Se respetan el interruptor del módulo de inquilinos y la caducidad de 30 minutos.
  - El simulador del administrador ya permite enviar un documento y tocar filas de una lista.
- **Pruebas nuevas** (`platform/tests/test_documentos.py`), 128 comprobaciones que cubren:
  - Aislamiento: otro inquilino, otra cuenta, un ex inquilino al terminar su arrendamiento, y que el inquilino sigue sin ver nada fiscal.
  - Validación de la subida y el tope por casa.
  - Cabeceras de descarga.
  - Permisos para retirar, y que la fila se conserva.
  - Avisos y sus fallos.
  - Todos los flujos de WhatsApp.
  - Límites de los mensajes de lista de Meta.
  - Simulador y CSP.
  - Que no hay ninguna llamada de red.

## 3. En curso
- Nada. El módulo está listo para revisión de QA y para que el CEO apruebe los textos en el simulador.

## 4. Bloqueos
- **Datos reales:** este módulo guardará identificaciones y comprobantes de domicilio, que son **datos personales sensibles**. Antes de usarlo con datos reales necesita el visto bueno de Legal (D-016).
  - En `mock` se avisa en pantalla que solo se suban archivos de prueba.
  - No se inventó ningún criterio legal.

## 5. Decisiones que esperan al CEO
Las marcadas **[CEO]** en la especificación se construyeron con el valor propuesto y se cambian con una línea:

1. **El ex inquilino pierde el acceso** al terminar su arrendamiento, incluso a lo que él mismo subió; el propietario lo conserva.
   - Recomendación: mantenerlo así.
2. **Word, Excel y ZIP siguen fuera** por el riesgo de macros.
   - Recomendación: mantenerlo así.
3. **Tope de 100 documentos activos por casa.** Se cambia con `SHARED_DOCS_MAX_PER_PROPERTY`.
4. **Quién puede retirar:** el propietario retira cualquier documento de su casa; el inquilino, solo los suyos.
5. **Categorías:** Contrato, Identificación, Póliza o seguro, Recibo de pago, Reglamento, Acta de entrega y Otro.
6. **Por WhatsApp, el propietario solo puede elegir casas que tienen inquilino activo.** Una casa vacía se maneja desde la web.
   - Recomendación: mantenerlo así, porque por WhatsApp no se ve con quién se comparte el documento.

Además, una cosa para aprobar: los textos del bot y de la plantilla. Se revisan en el simulador (*Admin → Simulador de WhatsApp*).

## 6. Próximos pasos
- Revisión de QA del módulo.
- El CEO prueba los flujos en el simulador y aprueba los textos y los valores [CEO].
- **Antes de arrancar la plataforma con `platform.db`:** sacar una copia de seguridad. La tabla nueva se creará al arrancar; es un cambio que solo añade, pero escribe en la base real.
- Cuando haya canal real: dar de alta en Meta la plantilla `aura_documento_nuevo`, que es de categoría utilidad.

## 7. Costo
- Ninguno. No hay dependencias nuevas: Pillow ya estaba instalada.
- Cada aviso por WhatsApp será una plantilla de utilidad más cuando el canal esté activo, con el mismo costo por conversación que las demás.

## Desviaciones respecto de la especificación (y por qué)
- **El botón dice «Guardar documento»**, no «Guardar en documentos»: el texto de la especificación tiene 21 caracteres y Meta admite 20.
- **La plantilla empieza con «Documento nuevo:»**, porque Meta rechaza plantillas que empiezan o terminan con una variable.
  - Queda así: «Documento nuevo: {{1}} subió un documento ({{2}}) al expediente de {{3}}. Puedes verlo y descargarlo en la plataforma, en «Documentos».»
- **El aviso en la web es un mensaje en la bandeja**, del autor al otro: no se creó un sistema de avisos nuevo.
  - El aviso por WhatsApp queda ligado a ese mensaje: si la persona responde deslizándolo, su respuesta llega a la bandeja.
- **Las fotos JPG y PNG se vuelven a guardar en su mismo formato y sin metadatos.** Así se elimina el EXIF con la ubicación GPS y cualquier cosa escondida en el archivo.
  - No se reducen de tamaño, para que una identificación escaneada siga siendo legible.
  - Los PDF se guardan tal como llegan, igual que los comprobantes.
- **Por WhatsApp, el archivo se valida en cuanto llega** (tamaño y tipo real) y se aparta en la carpeta de espera.
  - Así la persona se entera en el acto si no sirve, y no después de confirmar.
  - Si cancela o la conversación caduca, el archivo apartado se borra.
- **No se aplica límite de plan** a subir documentos: la especificación lo pone en todos los planes porque es una función manual.
- **Una foto con un texto que indica emergencia** («huele a gas») va directo al reporte, sin preguntar. Lo mismo pasa si la persona escribe una emergencia en medio del flujo de documentos.
- **Un administrador que entra a la pantalla del inquilino ve «sin arrendamiento»**: no se le asigna la casa de nadie. Su vista completa es la del propietario.

## Adenda — correcciones tras la revisión de QA (2026-12-04)

Corregido, con su prueba de regresión cada uno. Suite completa: **1178 pasaron, 0 fallaron, 19 suites**, corrida sin `PYTHONIOENCODING`.

- **M1:** las fotos de documentos y de tickets se reconstruyen solo con los píxeles. Desaparecen EXIF, XMP (con su GPS) y comentarios.
- **M2:** tope de 40 Mpx comprobado antes de decodificar. Una «bomba de descompresión» responde 400, no 500.
- **M3:** el ejecutor de pruebas ya funciona en una consola cp1252 (Windows) y en la Mac.
- **B1:** el tope de 100 por casa se vuelve a contar después de insertar y se deshace si se pasa.
- **B2:** un botón viejo del menú pulsado a mitad de flujo descarta los archivos en espera.
- **B3:** los archivos en espera y las conversaciones abandonadas se purgan al arrancar la app y en cada webhook.
- **B4:** queda documentado, sin cambio.

**A1/A2 sin cambiar:** espera la decisión del CEO entre la opción A y la B.
