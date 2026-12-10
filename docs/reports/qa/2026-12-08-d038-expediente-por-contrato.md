# QA — Reporte de estado

**Date:** 2026-12-08
**Reporting period:** bajo demanda, revisión de D-038 (rama `work/whatsapp-fase-b`, cambios sin commit en `platform/` y `docs/`)
**Filed to:** Aura/Reports/QA/2026-12-08-d038-expediente-por-contrato.md

## 1. Status summary (3 lines max)
Overall: **On track. A1 y A2 cerrados. Visto bueno de QA para la vista previa del CEO en simulación. NO apto para datos reales.**
Suite: **1407 pasaron, 0 fallaron, en 19 suites**, igual con y sin `PYTHONIOENCODING=utf-8`. `test_documentos.py` suelto con la consola cp1252 también pasa (264/0), así que M3 sigue cerrado.
Ningún hallazgo Alto. Uno Medio (el tope por casa deja al inquilino contar los documentos que no ve) que se resuelve con la Opción B que ya está ante el CEO. Tres Bajos.

## 2. Completed since last report

### Cómo se revisó
- Revisé el código de `git diff` sobre `platform/` y `docs/`: `scoping.py`, `documentos_servicio.py`, `routers/documentos.py`, `migrate.py`, `conservacion.py`, `models.py`, las dos plantillas y las pruebas nuevas (secciones 22 a 24 de `test_documentos.py`, `test_tenant.py`).
- Escribí dos sondas propias, cada una con su base desechable en `%TEMP%`, sin red:
  - **Sonda 1**, acceso, subida, avisos y tope: 44 de 44.
  - **Sonda 2**, migración, conservación y conteo en seco: 30 de 30.
- **`platform/data/platform.db` no se abrió.** `git status platform/data` está limpio.
- `migrate --simular` corrió sobre una **copia** de `platform-mock.db`, con la ruta de la copia pasada de forma explícita.

### 1. El inquilino ve solo su contrato activo: PASS
- **Escenario:**
  - Ana (contrato L1) sube su INE, y el propietario le liga un contrato. El propietario sube además un documento «Solo para mí».
  - Se termina L1 con la ruta «Terminar».
  - Entran Beto (L2) y Ciro (L3) en la misma casa, como cuartos rentados por separado.
- **Lo que ve Beto:**
  - Su lista no muestra la INE de Ana, el contrato de Ana, el privado ni el recibo de Ciro.
  - Ciro ve lo suyo y no la INE de Beto (A2).
- **Mismo 404 que lo inexistente.** Comparé el código, el cuerpo y las cabeceras (sin la fecha) contra un id inexistente:
  - descargar y retirar la INE de Ana, el contrato de Ana, el privado y el recibo de Ciro;
  - en sentido inverso, Ana ya sin contrato frente a la INE de Beto y frente a su propia INE.
  - Todos los casos son idénticos.
- **Tiempos:** un documento ajeno y uno inexistente pasan por la misma consulta (`scoping.py:376-392`), que devuelve `None` en los dos casos. No hay rama distinta que medir.
- **Conteos:** la pantalla del inquilino no muestra totales, y el mensaje del tope no da el número. Aun así, el tope sí filtra un conteo: ver M1.
- **Ana vuelve con un contrato nuevo (L4) en la misma casa:** no ve nada de Beto. Tampoco ve su INE de L1: ver B2.

### 2. Subida del propietario y manipulación del formulario: PASS, con B1
- **Destinos rechazados sin guardar nada:**
  - Contrato terminado: mensaje «ya no está vigente».
  - Contrato de otra casa suya: mensaje.
  - Contrato de otra cuenta: 404, con el mismo cuerpo que un contrato inexistente.
  - Casa de otra cuenta: 404.
  - Destino vacío o basura: «Elige para quién es».
- **Campos inyectados:** `scope=privado_propietario&lease_id=<ajeno>` se ignoran.
- **El inquilino no elige destino.** Le inyecté `destino`, `lease_id`, `scope` y `property_id` de otra casa, y el documento quedó en su propio contrato con `scope=contrato`.
- **CSRF:** una subida sin token se rechaza, tanto la del propietario como la del inquilino.

### 3. Pantalla del propietario: PASS
- Por casa aparecen las tres secciones, en orden: «Inquilino actual» (una por contrato activo), «Solo para mí» e «Inquilinos anteriores». Lo de Ana aparece agrupado bajo su contrato.
- Sin `style="`, `<script>` ni `onclick`. La prueba de CSP de la suite también lo cubre.
- Un administrador en `/owner/documentos`, con o sin `?propiedad=<ajena>`, no ve casas ni documentos ajenos.
- La descarga directa por id es otro camino: ver B3.

### 4. Migración de las filas existentes: PASS
- **`_alcance_de_fila`:** probé 13 casos y todos salen como se espera.
  - Tres van a un contrato: contrato único, contrato anterior terminado con fecha antes de la subida, e inquilino con contrato.
  - Una renovación va al contrato más reciente.
  - Quedan privados:
    - sin `lease_id`;
    - un contrato anterior terminado **sin** fecha;
    - un `lease_id` de otra casa;
    - una cuenta cruzada;
    - un `start_date` posterior a la subida;
    - dos cuartos activos;
    - un inquilino sin contrato en la casa;
    - un inquilino de otra cuenta;
    - un contrato terminado antes de la subida.
- **Nunca expone de más.** Para cada inquilino, lo visible después ⊆ lo visible antes según la regla vieja (Opción A). Además, una fila con `scope` NULL no la ve ningún inquilino.
- **Atomicidad:** inyecté una excepción en la quinta fila y no quedó ninguna clasificada.
  - Las filas se clasifican en un solo `commit`.
  - La línea `shared_document.alcance_d038` de la bitácora va en un `commit` aparte (`migrate.py:592-593`), sin efecto en el resultado.
- **Idempotencia:** la segunda corrida da `{contrato: 0, privado: 0}` y no escribe una segunda línea en la bitácora.
- **Bitácora:** `_alcance_de_fila` y `_pudo_estar_activo` no la leen. No se infiere ninguna fecha.
- **`_ensure_columnas_d038`:** quité la columna con `DROP COLUMN` y se recreó una sola vez en dos corridas. El índice `ix_shared_documents_lease_id` existe.
- **`--simular` sobre la copia del mock:** **en verde**, código de salida 0.
  - Primera pasada: tabla, columnas e índices nuevos, y `audit_log` 97 → 98.
  - Segunda pasada: «(sin cambios)».
  - Ver I2: la copia no tiene filas de documentos que clasificar.

### 5. Conservación: PASS
- Un privado no vence, aunque tenga un `lease_id` raro.
- Una fila con `scope` NULL no vence.
- Un contrato terminado sin `terminated_at` ni `end_date` no vence.
- Con una renovación vigente no vence.
- Con un término el 2030-01-01 a las 18:00 UTC vence el 2035-01-01. Se cuenta en la fecha de Cancún, como manda D-037.
- **Conteo en seco:**
  - Con el mismo estado, no escribe fila.
  - Si cambia el conteo, escribe una y no la repite.
  - Si vuelve al valor anterior (A → B → A), escribe otra vez. Es correcto: compara contra el último conteo registrado.

### 6. Avisos: PASS
- «Solo para mí» no crea mensaje en la bandeja, y por lo tanto tampoco plantilla.
- Lo ligado a L3 avisa solo a Ciro.
- La plantilla `aura_documento_nuevo` cuelga del mismo cálculo de destinatarios (`documentos_servicio.py:241-266`), y la suite lo verifica por WhatsApp (sección 22).

### 7. Regresión de D-037, modo de prueba de WhatsApp, cámara y aislamiento: PASS
- La suite completa está en verde.
- `capture="environment"` sigue en los dos formularios del propietario.
- WhatsApp sigue sin subir documentos: no hay ninguna llamada a `servicio.guardar` fuera de las dos rutas web.
- `scoped_documents` (fiscal) no cambió.

## 3. Findings (por severidad)

**M1 — Medio (privacidad, existencia por conteo). El tope por casa deja al inquilino calcular cuántos documentos hay que él no ve.** Archivos: `documentos_servicio.py:183` (`activos_de_casa(db, prop.id) >= MAX_POR_CASA`) y `:220` (`_mensaje_tope`).
- **Escenario (reproducido con el tope en 14):**
  - Beto ve 7 documentos.
  - Sube hasta que aparece «el expediente de la casa llegó a su límite».
  - Deduce que hay 14 − 7 = 7 documentos ocultos: los de Ana, el privado y los de Ciro.
- **Por qué importa:** si retira uno suyo y vuelve a probar, puede vigilar cuándo sube algo el otro inquilino de la casa o el propietario. No ve contenido, pero es justo el conteo de documentos ajenos que D-038 quiere ocultar. Que el mensaje no dé el número no lo impide, porque el inquilino conoce cuántos ve él.
- **Corrección:** la **Opción B** que Desarrollo ya presenta al CEO (tope por contrato para lo compartido y por casa para lo privado) lo cierra. Con B, al inquilino solo lo frenan sus propios documentos y los de su contrato.
- No bloquea la vista previa en simulación. Sí debe estar resuelto antes de datos reales.

**B1 — Bajo. Un `destino` manipulado tumba la subida del propietario con 500.** Archivo: `routers/documentos.py:322-325`.
- `"²".isdigit()` es `True` y `int("²")` lanza `ValueError`.
- Un número de 23 dígitos lanza `OverflowError` al llegar a SQLite.
- Las dos excepciones salen sin atrapar, así que la respuesta es 500.
- Solo lo provoca un propietario autenticado al manipular su propio formulario. No expone nada y no guarda nada, pero es un 500.
- Corrección: exigir `destino.isascii() and destino.isdigit() and len(destino) <= 9`, o atrapar el `int()`, y responder 400 con «Elige para quién es».
- Nota: `"١"` (dígito árabe) se convierte en 1 y se valida como cualquier id. No es un riesgo.

**B2 — Bajo (comportamiento para decidir). Una renovación hecha como contrato nuevo esconde al inquilino sus propios documentos anteriores.**
- **Escenario (reproducido):** Ana vuelve con L4 a la misma casa y ya no ve la INE que subió bajo L1.
- **Hoy la migración y la operación diaria no coinciden:**
  - La migración pasa lo que subió un inquilino a su contrato **más reciente**, «para que siga viéndolo tras una renovación» (supuesto 3 del reporte de Desarrollo).
  - En la operación diaria, al renovar no se mueve nada.
  - La conservación sí trata la renovación como continuidad (`conservacion.py:186-208`).
- **Impacto actual: bajo.** La interfaz no permite dar a un inquilino existente un segundo contrato, porque `create_tenant` rechaza un correo que ya existe (`owner_portal.py:461-463`). Solo pasa con datos sembrados o cargados por el administrador.
- **Qué hacer:** dejarlo anotado para cuando exista la renovación. Hay que decidir si el expediente sigue a la persona en esa casa o a cada contrato.

**B3 — Bajo (informativo, ya existía). El administrador descarga o retira cualquier documento por id desde `/owner/documentos/{id}/...`.**
- La descarga respondió 200 con la INE de una cuenta ajena.
- `scoped_shared_documents` da todo al administrador (`scoping.py:376`), y el POST de subida le deja usar cualquier casa (`scoping.py:99`).
- La **pantalla** cumple el supuesto 4 (solo sus casas). Las rutas por id no.
- Es coherente con «el administrador lo ve todo», pero no con la semántica de `owned_properties` en ese portal.
- No bloquea. Conviene que el CEO lo sepa al aprobar el supuesto 4.

**I1 — Informativo.** El docstring de `notificaciones.py:213-215` todavía dice «o los inquilinos con arrendamiento activo en ella». Ya no es cierto desde D-038.

**I2 — Informativo. El ensayo `--simular` prueba el esquema y el número de filas, no los valores.**
- `_diff` (`migrate.py:722-736`) no vería un `UPDATE` repetido. La idempotencia de `_clasificar_documentos` la prueban la sección 23 de la suite y la sonda 2, no el ensayo.
- La copia de `platform-mock.db` **no tiene tabla `shared_documents`**: el ensayo clasificó 0 filas.
- Hoy la migración de filas viejas no tiene datos reales en los que actuar.

## 4. Blockers
- **Vista previa en simulación:** no hay ningún bloqueo.
- **Datos reales:** siguen bloqueados por D-016 (Legal). Además, M1 queda atado a la decisión del tope.

## 5. Decisions awaiting the CEO
- **Tope de 100 por casa** (planteado por Desarrollo). QA recomienda la **Opción B**, ahora con un motivo más: la Opción A deja que un inquilino cuente los documentos ajenos (M1).
- **Supuestos 1 a 4 de Desarrollo:** QA no tiene objeción.
  - El supuesto 2 es la opción conservadora correcta: ante la duda, el documento queda privado.
  - El supuesto 3 queda condicionado a B2.
  - El supuesto 4 queda condicionado a B3: el administrador no ve casas ajenas en la pantalla, pero sí las abre por id.

## 6. Next steps (before next report)
- Desarrollo:
  - B1 (validación de `destino`) e I1 (docstring).
  - M1, cuando el CEO decida el tope.
  - B2, cuando exista la renovación.
- QA: volver a revisar B1 y M1 cuando estén corregidos.

## 7. Budget/cost impact (if any)
- Ninguno.

---

**Veredicto de QA:**
- **GO** para presentar D-038 al CEO en simulación. A1 y A2 están cerrados y verificados con pruebas propias.
- **NO-GO** para datos reales hasta que se resuelvan M1 (decisión del tope) y D-016.
- No se propone ningún deploy ni push.

---

## Verificación M1 2026-12-09

**Qué se revisó:**
- Decisión del CEO: «Ajuste 2026-12-09» en `DECISION_LOG.md`. Son 100 documentos por contrato y otros 100 «Solo para mí» por casa.
- `git diff` de `platform/app/documentos_servicio.py`, `platform/tests/test_documentos.py`, `MODULO_DOCUMENTOS.md`, `PENDIENTES.md` y el reporte de Desarrollo.
- Sonda nueva (sonda 3, 17/17), con base desechable. **`platform.db` no se abrió** y `git status platform/data` está limpio.

**Resultados**

| Punto | Resultado | Evidencia |
|---|---|---|
| El inquilino ya no deduce lo ajeno por el tope | **PASS** | Hay dos casas con el tope en 3. Una tiene 11 documentos ajenos (contrato anterior, otro cuarto, privados y filas sin alcance) y la otra está vacía. En las dos, el inquilino sube exactamente 3 y el 4.º se rechaza. Repetí la sonda 1 con el tope en 14: Beto ve 14 de 14, así que deduce 0 ocultos. El oráculo de M1 ya no existe. |
| ...ni por el mensaje | **PASS** | El texto del rechazo es **idéntico** en la casa llena y en la vacía: «Tu expediente ya tiene 3 documentos. Retira alguno de los que subiste, o pide a tu propietario que retire alguno.» Da un número, pero es el de su propio expediente, que él ve entero. No filtra nada. |
| Topes independientes | **PASS** | El contrato de Ciro lleno no afecta al de Beto, y viceversa. Lo privado lleno no afecta a los contratos. Retirar un privado no le da lugar al inquilino, pero sí a lo privado. Los conteos por contrato quedan en 3/3/3. |
| El propietario y el inquilino comparten el tope del contrato | **PASS** | El propietario no puede subir a un contrato lleno. Es correcto: es el mismo expediente y el inquilino lo ve todo. |
| Filas sin alcance (NULL) cuentan como privadas | **PASS** | Con 3 privados y 2 NULL y el tope en 3, lo privado está lleno, con el mensaje «Solo para mí». Nunca cuentan contra un inquilino (`documentos_servicio.py:100-117`). |
| Carrera concurrente | **PASS** | Anulé el aviso temprano y lancé 10 hilos reales sobre SQLite: un contrato vacío quedó con 3 documentos exactos, y lo privado también con 3 exactos. No quedaron bytes huérfanos de los rechazados. |
| Compatibilidad de variables | **PASS** | Solo con `SHARED_DOCS_MAX_PER_PROPERTY=3`, el tope es 3. Sin ninguna variable, es 100. Si están las dos, gana `SHARED_DOCS_MAX_PER_EXPEDIENTE`. Si la nueva está vacía, se usa la vieja. Las dos únicas referencias a los nombres viejos (`activos_de_casa`, `MAX_POR_CASA`) estaban en mi sonda, no en `platform/`. |
| Regresión | **PASS** | Sonda 1: 43/44. El único fallo es mi check «el mensaje no da número», que quedó obsoleto a propósito por el texto nuevo. Sonda 2: 30/30. |
| Suite completa | **PASS** | **1425 pasaron, 0 fallaron, en 19 suites**, con y sin `PYTHONIOENCODING=utf-8`. `test_documentos.py` pasa de 264 a 282. |

**Hallazgos nuevos**
- **I3 — Informativo (ya existía).** Un valor no numérico en `SHARED_DOCS_MAX_PER_EXPEDIENTE` o en `SHARED_DOCS_MAX_PER_PROPERTY` hace fallar la importación con `ValueError`, y la app no arranca (`documentos_servicio.py:79-80`). Con la variable vieja ya pasaba lo mismo. Falla de forma ruidosa y al arrancar, así que no lo considero un defecto. Se anota por si Infra configura el valor.

**Veredicto M1:**
- **M1 queda CERRADO.**
- Lo demás del reporte sigue igual:
  - **GO** para presentar D-038 al CEO en simulación.
  - **NO-GO** para datos reales mientras falte el visto bueno de Legal (D-016).
  - B1, B2, B3, I1 e I2 siguen abiertos. Ninguno bloquea la vista previa.
