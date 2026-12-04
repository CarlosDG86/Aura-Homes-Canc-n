# QA — Reporte de estado

**Date:** 2026-12-04
**Reporting period:** revisión bajo demanda del módulo de documentos compartidos (sin commit, rama `work/whatsapp-fase-b`, sobre a648905)
**Filed to:** Aura/Reports/QA/2026-12-04.md

## 1. Status summary (3 lines max)
Overall: **Visto bueno para la vista previa del CEO en simulación, a condición de presentarle A1 como decisión. NO apto para datos reales.**
Suite: **1146 pasaron, 0 fallaron, en 19 suites**, pero solo con la consola en UTF-8. Con la consola por defecto de Windows, `test_documentos.py` revienta y el ejecutor también (M3).
Lo más grave: **el inquilino nuevo de una casa descarga la INE y los recibos del inquilino anterior.** Las fotos conservan además la ubicación GPS en los metadatos XMP.

## 2. Completed since last report
- Suite completa con `PYTHONIOENCODING=utf-8`: **1146 / 0 / 19** (test_documentos 128, test_whatsapp 187). Coincide con lo que reporta Desarrollo.
- Sin esa variable (consola cp1252, la que trae Windows): `test_documentos.py` sale con código 1 en la línea 495, y `run_all.py` se cae con `UnicodeEncodeError` al imprimir la traza (ver M3).
- Revisión de código: `documentos_servicio.py`, `routers/documentos.py`, las dos plantillas, y los cambios en `docstore`, `scoping`, `models`, `notificaciones`, `bot`, `cliente`, el simulador y `test_whatsapp` (secciones 16 y 20).
- Tres sondas propias, cada una con su base desechable en un directorio temporal. **Nunca se tocó `platform.db`**, y no hubo ninguna llamada de red.

### Qué está bien (verificado)
- **`scoped_documents` (fiscal) no cambió**, y en `scoped_shared_documents` no hay ninguna consulta a `documents`. No hay camino nuevo hacia un comprobante fiscal.
- **Ex inquilino:** al terminar su arrendamiento pierde el acceso (404). Un documento ajeno y uno inexistente dan el mismo 404.
- **CSRF:** subir y retirar sin token responde 403. **CSP:** ninguna de las dos plantillas tiene JS ni CSS en línea.
- **Descarga:** siempre `attachment`, `application/octet-stream`, `nosniff` y `CSP: sandbox`. El nombre en disco es un uuid y el que se muestra pasa por `sanear_nombre` (solo ASCII, sin `/`, `..` ni comillas). `ruta_absoluta` impide salirse de la carpeta. No encontré path traversal.
- **Tipo por bytes:** solo PDF, JPG y PNG; el XML se rechaza. Lo que va pegado al final de una JPG (un políglota con HTML) se elimina al re-guardarla.
- **Retirar:** el inquilino solo retira lo suyo (botón y servidor), el propietario cualquiera de su casa. El motivo es obligatorio, la fila se conserva y la descarga de un retirado da 404.
- **WhatsApp:**
  - Un id de lista fabricado (`d_casa_<casa de otra cuenta>`) se rechaza, porque las candidatas salen de `scoping` y se vuelven a comprobar al guardar.
  - Una emergencia a mitad del flujo de documentos abre el reporte de emergencia.
  - Un PDF a mitad de un reporte recibe el texto previsto.
  - Cancelar y la caducidad borran el archivo apartado.
  - Se respetan los límites de lista de Meta (10 filas, 24 y 20 caracteres) y el interruptor del módulo de inquilinos.
- **Avisos:** cuando sube el inquilino, se avisa al propietario de la casa; cuando sube el propietario, a los inquilinos con arrendamiento activo en ella. Un fallo del aviso no tumba la subida.

### Hallazgos, de mayor a menor severidad

**A1 — Alto (datos personales sensibles). El inquilino nuevo ve y descarga los documentos del inquilino anterior.** `scoping.py:342-380` (`scoped_shared_documents` filtra por casa, nunca por `lease_id`).
Escenario (reproducido): Ana sube «INE_Ana.pdf» (Identificación) → su arrendamiento termina → entra Beto con un arrendamiento nuevo en la misma casa → `/inquilino/documentos` lista la INE de Ana, y `/inquilino/documentos/1/descargar` responde **200**. Lo mismo pasa con sus recibos y con un acta de entrega a su nombre.
La regla 1 de la especificación, leída al pie de la letra, lo permite («el expediente es de la casa»), pero nadie decidió que un desconocido reciba la identificación de otra persona. Es una decisión del CEO y de Legal, no algo que Desarrollo pueda suponer. Propuesta de QA:
- Que el inquilino vea solo lo subido bajo su propio arrendamiento (`lease_id`).
- Más lo que el propietario marque como «de la casa», por ejemplo el reglamento.

**A2 — Medio. Varios inquilinos activos en una misma casa ven los documentos de los demás.** Misma causa que A1.
Escenario (reproducido): con dos arrendamientos activos en la misma casa (el modelo lo permite: cuartos rentados por separado), Ciro ve «recibo_Beto.pdf». Los avisos del propietario también llegan a todos. Se resuelve con la misma decisión que A1.

**M1 — Medio (privacidad). Al re-guardar una JPG se quitan el EXIF pero NO el XMP ni el comentario: la ubicación GPS sobrevive.** `docstore.py:149-178` (`_limpiar_imagen`).
Escenario (reproducido): una JPG con GPS en XMP (como las que guardan muchos teléfonos y editores) y un comentario sale de `validar_expediente` con `exif:GPSLatitude` y el comentario intactos. Pillow 11 copia `xmp` y `comment` de `img.info` al guardar.
- La PNG sí sale limpia (sin tEXt/iTXt, EXIF ni XMP).
- **El mismo defecto ya estaba en las fotos de los tickets** (`uploads.recodificar_foto`, reproducido): las pruebas solo buscan el GPS en el EXIF.
- Corrección: guardar con `img.info` vacío (`img.info = {}`), o copiar solo los píxeles a una imagen nueva, y añadir una prueba con XMP.

**M2 — Medio. Una imagen bomba hace fallar la subida con 500, y por debajo del tope puede ocupar cientos de MB.** `docstore.py:162-167`.
Escenario (reproducido): una PNG de 85 KB y 9500×9500 px lanza `DecompressionBombError`, que no está entre las excepciones atrapadas → la subida web responde **500**. Una de 7000×7000 (46 KB) se acepta y se decodifica entera (entre 40 y 80 Mpx Pillow solo avisa).
- En una RGBA de 80 Mpx son unos 320 MB por petición, en una máquina pequeña.
- Corrección: atrapar `Image.DecompressionBombError` → 400; convertir `DecompressionBombWarning` en error, o comprobar `img.size` antes de `load()`.

**M3 — Medio (proceso). La suite solo pasa con la consola en UTF-8.** `tests/test_documentos.py:495` y `530` imprimen «≤».
- Con la consola por defecto de Windows (cp1252), la suite sale con código 1.
- `tests/run_all.py:56` (ya existía) se cae al imprimir el carácter de reemplazo `\ufffd`, así que el ejecutor tampoco da un total.
- Quien corra la suite en otra máquina (por ejemplo el Mac mini de Infra con otra configuración) verá un rojo falso.
- Corrección: «<=» en las etiquetas; en `run_all.py`, `sys.stdout.reconfigure(errors="replace")`, o pasar `PYTHONIOENCODING=utf-8` a los subprocesos.

**B1 — Bajo. El tope de 100 por casa se rebasa con subidas simultáneas.** `documentos_servicio.py:102-128`: se cuenta primero y se inserta después, sin bloqueo.
Reproducido con el tope en 5: ocho subidas simultáneas dejaron 10 activos. Para rebasarlo de verdad hacen falta muchas subidas a la vez desde cuentas legítimas, así que el impacto es bajo.

**B2 — Bajo. Un botón viejo («Mis tickets» o «Escribir al dueño») a mitad del flujo de documentos deja el archivo apartado en disco.** `bot.py` `_inquilino`: `_mis_tickets` e `_iniciar_mensaje` hacen `guardar(...)` sin `_descartar_fotos`.
Reproducido: queda 1 archivo en `whatsapp-pendientes`. Solo lo borra la purga de 24 h, que únicamente corre cuando alguien aparta otro archivo; si nadie vuelve a mandar uno, se queda para siempre. Puede ser una INE.

**B3 — Bajo (Legal). Los archivos apartados de conversaciones abandonadas solo se purgan al apartar otro**, y la caducidad de 30 min solo se aplica cuando ese mismo teléfono vuelve a escribir. Mismo patrón que L6 del 2026-12-03, ahora con identificaciones. Recomendación: una purga periódica o al arrancar.

**B4 — Bajo. El tope de 5 MB se comprueba después de recibir el cuerpo entero.** El middleware de CSRF lee el multipart completo (tope global de 26 MB por `Content-Length`), y `_leer` corta después a 5 MB + 1. Es aceptable con el tope global; se anota porque la consigna pedía «antes de leerlo todo».

**I1 — Informativo.**
- Un administrador que entra por `/owner/documentos` ve los expedientes de **todas** las casas (`scoped_properties`), pero en el selector solo ve las suyas (`owned_properties`).
- Puede retirar cualquier documento y, por `assert_can_assign_property`, subir a cualquier casa. Es coherente con su alcance; sus subidas avisan a los inquilinos como si vinieran de él.

## 3. In progress
- Nada. Volveré a verificar cuando Desarrollo entregue las correcciones.

## 4. Blockers
- **Vista previa en simulación:** nada la bloquea, siempre que A1 y A2 se le presenten al CEO como decisión y no como comportamiento aprobado.
- **Datos reales:** bloqueado por A1/A2 (decisión del CEO y de Legal), M1 y M2, y por el visto bueno de Legal (D-016) para guardar identificaciones.

## 5. Decisions awaiting the CEO
- **¿Quién ve el expediente cuando cambia el inquilino o cuando hay varios en la casa?** (A1, A2)
  - Opción A (lo construido): todo inquilino activo de la casa ve todo, incluido lo de inquilinos anteriores. Costo: entrega identificaciones y recibos a terceros.
  - Opción B: cada inquilino ve lo subido bajo su arrendamiento, más los documentos que el propietario marque como «de la casa». Costo: un campo más y una casilla al subir.
  - Recomendación de QA: **B**.
- Los seis valores [CEO] del reporte de Desarrollo no tienen objeción de QA, salvo el n.º 1: «el ex inquilino pierde el acceso» está bien, pero no basta, ver A1.

## 6. Next steps (before next report)
- Desarrollo: M1 (incluidas las fotos de tickets), M2 y M3; B2. A1/A2 después de que decida el CEO.
- QA: volver a revisar y correr la suite con y sin UTF-8.

## 7. Budget/cost impact (if any)
- Ninguno.
