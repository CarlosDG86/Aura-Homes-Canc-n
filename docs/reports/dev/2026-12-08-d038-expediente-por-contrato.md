# Desarrollo — Reporte de estado

**Date:** 2026-12-08
**Reporting period:** bajo demanda, D-038 en el expediente compartido (rama `work/whatsapp-fase-b`, sin commit ni push)
**Filed to:** Aura/Reports/Dev/2026-12-08-d038-expediente-por-contrato.md

## 1. Status summary (3 lines max)
Overall: **On track. D-038 construido y probado en simulación. Falta la revisión de QA y el visto bueno del CEO a la pantalla.**
Cierra A1 y A2 de QA: un inquilino ve solo los documentos de su contrato activo. El inquilino nuevo ya no ve la INE del anterior, ni dos inquilinos de la misma casa se ven entre sí.
Suite: **1425 pasaron, 0 fallaron, en 19 suites**, igual con y sin `PYTHONIOENCODING=utf-8` (antes 1337; test_documentos pasa de 197 a 282 y test_tenant de 74 a 77).

## 2. Completed since last report

### Datos
- `shared_documents.scope` (`contrato` | `privado_propietario`), nullable y sin valor por omisión. `lease_id` ya existía; ahora significa «el contrato al que pertenece» y queda vacío en los privados. Índice nuevo `ix_shared_documents_lease_id`.
- Se crean con `migrate._ensure_columnas_d038`, que es idempotente y va registrada en `migrar()`.
- **Clasificación de las filas que ya existían** (`migrate._clasificar_documentos`):
  - Corre en cada arranque y solo toca filas con `scope` vacío, así que la segunda corrida no cambia nada.
  - Todo va en una sola transacción, con una línea en la bitácora (`shared_document.alcance_d038`).
  - Criterio:
    - Lo subió un inquilino: va a su contrato más reciente en esa casa. Si no tiene contrato ahí, queda privado.
    - Lo subió el propietario: va al contrato que estaba activo en la casa al subir, que es el `lease_id` que la plataforma escribió en ese momento. Se acepta solo si es de esa casa, si las fechas no lo contradicen y si **ningún otro contrato de la casa pudo estar activo a la vez**. Sin `lease_id`, queda privado.
    - Cualquier duda: `privado_propietario`.
  - No se infiere ninguna fecha desde la bitácora.

### Alcance y pantallas
- **`scoping.scoped_shared_documents`:** el inquilino ve solo `scope = contrato` con `lease_id` de un contrato suyo, activo y de la misma casa que el documento. El propietario ve todo lo de sus casas; el administrador, todo.
- **404 idéntico** a un documento inexistente en todo lo demás: lo de otro contrato, lo privado, lo de otra cuenta, y un contrato propio ya terminado. Vale para ver, descargar y retirar.
- **`documentos_servicio.guardar`:**
  - Inquilino: siempre a su contrato activo en esa casa; sin contrato, 404.
  - Propietario: el contrato que elija, validado de nuevo en el servicio (activo, de ESA casa y de ESA cuenta; si no, 400 y no se guarda nada), o «Solo para mí».
  - Avisos: lo ligado a un contrato avisa solo a ese inquilino; lo privado no avisa a nadie.
- **Ruta del propietario:** campo obligatorio `destino`, con el id del contrato o `privado`.
  - Un contrato de otra cuenta, o que no existe, responde 404.
  - Uno terminado, o de otra casa suya, recibe un mensaje y no se guarda nada.
  - Si no eligió destino, o lo que llega no es válido: «Elige para quién es».
  - Todo se valida antes de leer el archivo.
- **Pantalla del propietario:**
  - Por casa, tres secciones: «Inquilino actual» (una por contrato activo, con su nombre), «Solo para mí» e «Inquilinos anteriores» (agrupado por contrato terminado, con nombre y fechas).
  - Lo anterior es solo descarga, y se puede retirar con motivo.
  - Para subir se elige primero la casa; con una sola casa ya viene elegida.
  - «Para el inquilino actual» aparece solo si la casa tiene contrato activo.
- **Pantalla del inquilino:** muestra solo su contrato y dice que nadie más lo ve.
- **CSP:** las dos plantillas siguen sin JS ni CSS en línea.

### Conservación (D-037)
- Ahora decide el alcance, no quién subió el documento.
- Lo ligado a un contrato sigue el plazo del inquilino de ese contrato en esa casa, con las renovaciones incluidas.
- Lo privado del propietario, y lo que no tiene alcance, nunca se purga automáticamente.
- Un contrato terminado sin `terminated_at` ni `end_date` nunca dispara la purga. No se rellena la fecha.

### WhatsApp
- Sin cambios de código. El bot solo da el enlace a «Documentos» y no muestra listados ni conteos.
- La plantilla `aura_documento_nuevo` ya sigue la nueva regla de avisos, y hay pruebas que lo verifican.

### Pruebas nuevas (`platform/tests/test_documentos.py`, secciones 22 a 24, y ajustes en la 3)
- Inquilino nuevo frente a inquilino anterior: la INE del otro da 404 en lista, descarga y retiro, en los dos sentidos.
- Dos inquilinos activos en la misma casa no se ven entre sí (A2).
- «Solo para mí» es invisible para el inquilino.
- El propietario ve las tres secciones en orden, con nombre y fechas.
- No se puede ligar un documento a un contrato terminado, de otra casa, de otra cuenta o inexistente, ni a un destino vacío o basura. El servicio también lo rechaza.
- Aislamiento entre cuentas: propietario e inquilino.
- Avisos en la bandeja y por WhatsApp según el alcance.
- Migración: 11 casos, doble corrida, clasificación al arrancar y la columna añadida a una tabla vieja.
- La purga respeta el alcance.
- CSP.

### Documentación
- `docs/documentos/MODULO_DOCUMENTOS.md`: la Opción A ya no figura como vigente; se documentan las reglas, la migración y la conservación.
- Fila de documentos de `docs/PENDIENTES.md`.

### Ensayo de migración
- Se hizo `python -m app.migrate --simular` sobre una **copia de `platform-mock.db`** en el directorio temporal. `platform.db` no se abrió.
- **Correcciones tras la revisión de QA del 2026-12-08** (`docs/reports/qa/2026-12-08-d038-expediente-por-contrato.md`):
  - **B1:** un `destino` que parece número pero no es un id posible («²», «١», más de 9 dígitos) ya no da 500. Responde el mismo 404 que un contrato inexistente y no guarda nada. Hay 4 pruebas nuevas en `test_documentos`.
  - **I1:** el comentario de `notificaciones.notificar_documento` ahora describe la regla de avisos de D-038.
  - B2 y B3 no se tocaron.
- **M1, tope por contrato (decisión del CEO, 2026-12-09):** 100 documentos activos por contrato y otros 100 «Solo para mí» por casa, aparte. Lo de un contrato no cuenta para otro ni para lo privado, y al revés.
  - Los retirados siguen sin contar.
  - Se mantiene la protección contra subidas simultáneas, con el segundo conteo dentro de la transacción, ahora por expediente.
  - El mensaje al inquilino solo habla de *su* expediente.
  - Pruebas: el escenario de QA con un tope de 3 (con 6 documentos ajenos en la casa, al inquilino le caben exactamente 3), dos contratos de la misma casa con topes independientes, lo privado con su propio tope, cómo libera lugar un documento retirado, y carreras por contrato y por lo privado.
- La primera pasada crea la tabla, la columna y los índices. La segunda pasada, tras la corrección de abajo: «(sin cambios)», **ensayo en verde**.
- **Corrección del ensayo (pedida por la coordinación):** el conteo en seco de `conservacion.al_arrancar` escribe la fila `conservacion.conteo` en `audit_log` solo si los números cambiaron respecto al último conteo registrado; en el log del proceso sale en cada arranque. La verificación de idempotencia de `--simular` no se tocó. Pruebas en `test_tenant.py`: arranques seguidos con el mismo estado no escriben fila; si cambia el conteo, escribe una; y no la repite.

### Archivos tocados
- `platform/app/notificaciones.py` (comentario), `platform/app/models.py`, `platform/app/migrate.py`, `platform/app/scoping.py`, `platform/app/documentos_servicio.py`, `platform/app/routers/documentos.py`, `platform/app/conservacion.py`
- `platform/app/templates/owner_documentos.html`, `platform/app/templates/tenant_documentos.html`
- `platform/tests/test_documentos.py`, `platform/tests/test_tenant.py`
- `docs/documentos/MODULO_DOCUMENTOS.md`, `docs/PENDIENTES.md`

## 3. In progress
- Nada. Espera la revisión de QA.

## 4. Blockers
- **Ninguno para la vista previa en simulación.**
- ~~El ensayo `migrate --simular` fallaba por la fila `conservacion.conteo` de cada arranque~~: **resuelto** (ver sección 2, «Corrección del ensayo»).
- **Datos reales:** siguen bloqueados por D-016 (visto bueno de Legal).

## 5. Decisions awaiting the CEO
- **Visto bueno a la pantalla del propietario.**
  - Ahora hay que elegir la casa antes de subir.
  - El campo «¿Para quién es?» es obligatorio y empieza vacío, para que nadie lo deje en la opción equivocada.
- ~~Tope de 100 documentos por casa~~: **decidido el 2026-12-09, por contrato** (ver sección 2).
- **Supuestos que tomé (confirmar o corregir):**
  1. Con varios contratos activos en una casa, «Para el inquilino actual» ofrece una opción por inquilino.
  2. En la migración, un documento del propietario en una casa donde hubo un contrato anterior terminado **sin** fecha real de término queda **privado**, porque no se puede probar que no estaba activo al subir.
     - Es el caso más común en los datos viejos de simulación: el inquilino actual deja de ver ese documento.
     - El propietario lo conserva y puede volver a subirlo a su contrato.
  3. Lo que subió un inquilino va a su contrato **más reciente** en esa casa, aunque lo haya subido bajo uno anterior. Es la misma persona, y así sigue viéndolo tras una renovación.
  4. Un administrador que entra por `/owner/documentos` ve en las secciones solo las casas que él mismo posee. Antes, con el filtro en «Todas», veía en la lista documentos de todas las casas (I1 de QA). Para dar soporte tiene el panel de administración.

## 6. Next steps (before next report)
- QA:
  - Revisar D-038 y correr la suite con y sin UTF-8.
  - Probar en simulación el cambio de inquilino: terminar a uno y dar de alta a otro en la misma casa.
- Desarrollo: nada pendiente de D-038.

## 7. Budget/cost impact (if any)
- Ninguno.
