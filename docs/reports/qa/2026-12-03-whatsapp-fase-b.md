# QA — Reporte de estado

**Date:** 2026-12-03
**Reporting period:** revisión bajo demanda de la Fase B (canal de WhatsApp, D-036), sin commit, rama `work/feedback-usuarios`
**Filed to:** Aura/Reports/QA/2026-12-03.md

## 1. Status summary (3 lines max)
Overall: **Visto bueno para la vista previa del CEO en simulación; NO apto para modo real.**
Suite completa en verde: **968 comprobaciones, 0 fallos, 18 suites** (coincide con lo que reporta Desarrollo). Ninguna fuga entre cuentas ni llamada de red a Meta en simulación.
Cuatro defectos medios (dos de emergencias) deben corregirse antes del modo real; dos de ellos cambian textos que el CEO verá en el simulador.

## 2. Completed since last report
- Suite completa: `cd platform && .venv/Scripts/python.exe tests/run_all.py` → **TOTAL: 968 pasaron, 0 fallaron, en 18 suites** (test_whatsapp 137; el resto igual que antes, 831).
- Revisión de código: `app/whatsapp/{cliente,bot,vinculo}.py`, `app/tickets_servicio.py`, `app/notificaciones.py`, `app/routers/whatsapp.py`, las dos plantillas nuevas y los cambios en `tenant.py`, `owner_portal.py`, `models.py`, `security.py`, `uploads.py` y `main.py`.
- Sondas propias contra una base desechable en un directorio temporal (mismo aislamiento que la suite, `DATA_MODE=mock`, trampas en `_transporte_live`/`_descarga_live`). **Nunca se tocó `platform.db`.** Cero llamadas de red en todas las sondas.

### Qué está bien (verificado)
- **Aislamiento:** toda lectura pasa por `scoped_tickets` / `scoped_leases` / `scoped_users`. Un folio ajeno y uno inexistente reciben el mismo texto (`bot.py:544-548`). Una respuesta citando un aviso solo vale si ese aviso se le envió a esa misma persona (`bot.py:439`) y después se vuelve a pasar por el alcance (`bot.py:491`, `504`, `509-512`). Un teléfono que pasa a otra persona no hereda la conversación (`bot.py:404`). No encontré ningún camino por el que un teléfono vinculado lea o escriba tickets, mensajes o casas de otra cuenta.
- **Firma:** HMAC-SHA256 sobre el cuerpo crudo (`await request.body()` antes de parsear), comparación en tiempo constante (`cliente.py:405`); en modo real sin secreto, 403 (`routers/whatsapp.py:85-88`); en simulación con secreto, se verifica; en simulación sin secreto, se acepta sin firma (aceptable: la plataforma no está publicada).
- **Idempotencia:** consulta previa más índice único en `wa_message_id` con `IntegrityError` capturado (`bot.py:279-299`).
- **Códigos:** `secrets.randbelow`, HMAC con `SECRET_KEY` (que en producción no puede ser la de ejemplo), 10 minutos, un solo uso, el anterior se anula al emitir otro, 5 fallos por teléfono y hora.
- **Robo de teléfono:** no se reasigna un número de otra persona activa; un vínculo revocado o de un usuario inactivo no da identidad; el administrador no puede vincular.
- **Sin red en simulación:** las dos únicas salidas a `graph.facebook.com` (`cliente.py:211-235` y `350-371`) solo se alcanzan si `is_mock()` es falso, y `is_mock()` lee `DATA_MODE` en cada llamada.
- **CSRF:** la exención es exactamente `/webhooks/whatsapp` (coincidencia exacta, `security.py:207`).
- **CSP:** ninguna de las dos plantillas nuevas tiene JavaScript ni estilos en línea; la confirmación usa `data-confirm`.
- **Datos personales en modo real:** el cuerpo de los mensajes entrantes y salientes no se guarda (`bot.py:290`, `cliente.py:253`), comprobado en sonda.
- **Formulario web tras la extracción a `tickets_servicio.py`:** mismo orden y mismas validaciones; el único cambio de comportamiento es el aviso al propietario, que es intencional y no puede tumbar la petición. Las 33 pruebas de `test_tenant` siguen en verde.
- **Regla del plan:** la IA solo con `AGENTE_MENSAJERIA` (Standard + y Enterprise +), llave y presupuesto; todo `AgentUnavailable` cae al menú guiado sin perder lo escrito.

### Hallazgos, de mayor a menor severidad

**M1 — Medio (seguridad). «CANCELAR» después de una emergencia dice «lo dejé sin enviar», pero el ticket ya existe y el propietario ya fue avisado.** `bot.py:613-618`.
Escenario (reproducido): el inquilino escribe «Huele a gas en la cocina» → se crea el ticket de emergencia y se avisa al propietario → el inquilino escribe «cancelar» → responde «Listo, lo dejé sin enviar. ¿Algo más?». El ticket sigue abierto. El inquilino cree que el propietario no sabe nada y el propietario recibe una emergencia que el inquilino cree retirada. Corrección: en el estado `EMERGENCIA`, «cancelar» y «menú» deben cerrar como «LISTO» y decir que el reporte ya se envió.

**M2 — Medio (seguridad). Una emergencia escrita en el paso de confirmación se ignora.** `bot.py:997-1015`.
Escenario (reproducido): durante el resumen («¿Lo creo?») el inquilino escribe «Ahora sale humo de la lavadora» → se vuelve a mostrar el resumen sin ese texto → «sí» crea un ticket de prioridad **media**, sin los pasos de seguridad y sin el aviso de emergencia. El texto se pierde. Corrección: aplicar `_es_emergencia` al texto libre en `R_CONFIRMAR` (e `R_IA` ya lo hace) y añadirlo a la descripción.

**M3 — Medio. El interruptor `TENANT_MODULE_ENABLED=false` no apaga WhatsApp.** `bot.py:334-357`; `notificaciones.py` tampoco lo consulta.
Escenario (reproducido): con el módulo de inquilinos desactivado, `/inquilino` responde 503, pero un teléfono ya vinculado sigue creando tickets y enviando mensajes por WhatsApp. El interruptor existe para apagar la superficie del inquilino; ahora tiene una puerta lateral. Corrección: si el módulo está apagado, un teléfono de inquilino recibe un texto fijo (o el genérico) y no se le envían avisos.

**M4 — Medio. Los atajos de texto «1» y «reportar» se convierten en la descripción del ticket.** `bot.py:624` más `bot.py:847`.
Escenario (reproducido): en el menú, el inquilino escribe «reportar» → el bot toma «reportar» como «qué pasa» y salta a «¿En qué parte de la casa es?» → la descripción real («Gotea el lavabo») acaba como **lugar** y el ticket se titula `'reportar'` (con «1», se titula `'1'`). El propietario recibe un reporte sin sentido. Corrección: `trae_contenido` debe ser falso cuando el texto es la propia orden del atajo.

**L1 — Bajo (seguridad). Los pasos de seguridad salen después de crear el ticket y avisar al propietario.** `bot.py:1057-1069`.
En modo real, el aviso al propietario puede tardar hasta 8 s (`TIMEOUT_S`) antes de que el inquilino reciba qué hacer, y si `crear_ticket` lanza una excepción el inquilino solo recibe «algo falló» y **nunca** los pasos de seguridad. Recomendación: enviar `T_SEGURIDAD` primero (sin folio, o con el folio en un segundo mensaje).

**L2 — Bajo. El freno de 5 intentos se puede rebasar con mensajes simultáneos.** `vinculo.py:166` y `bot.py:362`.
El fallo se anota en la fila entrante **después** de validar, así que las peticiones concurrentes cuentan antes de que se escriban los fallos. En sonda, 20 códigos simultáneos desde un teléfono dieron 7-8 intentos evaluados en lugar de 5. No es explotable de forma práctica (el espacio es de 10^6 y el código dura 10 min), pero el freno además es solo por teléfono, sin tope global. Recomendación: contar todo mensaje entrante con forma de código en la última hora, sin importar el resultado, y añadir un tope global por hora.

**L3 — Bajo. Un texto que contiene `AURA-NNNNNN` se toma siempre como código, en cualquier estado.** `bot.py:329-332`.
Escenario (reproducido): mientras escribe al propietario, «Mi código de portón es AURA-123456» → no se envía el mensaje, responde «Ese código no es válido» y cuenta como intento fallido; cinco así bloquean al teléfono una hora. Recomendación: solo interpretar códigos cuando el teléfono no está vinculado, o cuando el mensaje es esencialmente el código.

**L4 — Bajo. Una cabecera de firma con caracteres no ASCII produce 500 en lugar de 401.** `cliente.py:405`.
`hmac.compare_digest` con `str` no ASCII lanza `TypeError`. Se rechaza igual (no hay omisión de la firma), pero ensucia los registros y le muestra a Meta un 500. Recomendación: comparar `bytes` (`.encode()`) o atrapar la excepción → `False`.

**L5 — Bajo. Un payload con forma inesperada hace fallar la tarea en segundo plano sin control.** `routers/whatsapp.py:66-72`; `bot.py:239-246`, `275`.
`entry`/`messages` que no son diccionarios, o `from` numérico, lanzan fuera del `try` de `procesar_mensaje`. El webhook ya respondió 200 y el proceso no se cae, pero se pierden los mensajes restantes del mismo lote y queda una traza sin registrar. Con firma real es improbable que venga de Meta. Recomendación: `try/except` con `log.exception` en `_procesar_en_segundo_plano` y validar los tipos de cada elemento.

**L6 — Bajo (Legal). En modo real, el texto de un reporte abandonado se queda indefinidamente en `whatsapp_conversations.data`.** `bot.py:226-230`, `401-407`.
Verificado: en `live`, la descripción («Mi vecino Juan Pérez rompió la ventana») queda en `data` hasta que ese mismo teléfono vuelve a escribir. La caducidad de 30 min solo se aplica al recibir el siguiente mensaje; no hay purga. Desarrollo ya lo declaró en su Anexo C. Recomendación: purgar `data` de conversaciones caducadas (en la purga ya existente de fotos a las 24 h, o al arrancar).

**L7 — Bajo. Un inquilino con dos arrendamientos activos puede ver mezcladas las casas.** `notificaciones.py:119-120` usa `.first()` sin orden; `bot.py:597-601` usa el más reciente.
Si los dos arrendamientos son de propietarios distintos, el aviso a uno puede nombrar la casa del otro (es decir, el título de una casa de otra cuenta). Hoy es un caso que solo puede darse con datos de prueba. Recomendación: usar `Message.property_id` cuando exista y ordenar igual en los dos sitios.

**I1 — Informativo. «Sin red en simulación» cubre a Meta, no a Anthropic.** `bot.py:820-835`, `ai_agent.py:149-185`.
`draft_ticket` no consulta `DATA_MODE`. Si alguien pone `ANTHROPIC_API_KEY` en la máquina, el simulador de una cuenta Standard + o Enterprise + llamará a la API de Anthropic (los datos son ficticios, pero hay costo). Es la primera vez que `draft_ticket` tiene quien lo llame. Hoy `.env` no tiene la llave. Tiene que ser una decisión explícita, no un efecto secundario.

## 3. In progress
- Nada. Volveré a verificar M1-M4 y L1-L5 cuando Desarrollo entregue las correcciones, idealmente cada una con su propia prueba.

## 4. Blockers
- **Vista previa del CEO en simulación:** nada la bloquea.
- **Modo real:** bloqueado por M1-M4 y, además, por todo lo de la §9 de la especificación (número, Meta Business, plantillas aprobadas, HTTPS público, visto bueno de Legal según D-016).

## 5. Decisions awaiting the CEO
Opinión de QA sobre las desviaciones que declaró Desarrollo:
- **Emergencia sin botón (ticket inmediato).** Es una buena decisión: un aviso sin folio no se puede responder ni rastrear. Hay que corregir M1 y M2 junto con ella, y conviene L1. Recomendación de QA: **Opción A**, con esas correcciones.
- **Botón «Escribir al dueño».** Correcto en lo técnico: Meta limita los títulos a 20 caracteres y el código lo hace cumplir (`cliente.py:295-297`). La palabra es decisión del CEO; «Mensaje al dueño» (16) también cabe.
- **El administrador no puede vincular.** Correcto: la especificación solo habla de inquilinos y propietarios, y un teléfono sin segundo factor con alcance de toda la plataforma sería el peor caso de robo.
- **Avisos siempre como plantilla.** Correcto y más simple de probar. Ojo: si Meta rechaza una plantilla, ese tipo de aviso no saldrá (quedará como `error` en la bitácora sin afectar a la web). Las variables (nombre del inquilino, casa, texto) viajan a Meta: debe cubrirlo el aviso de privacidad.

## 6. Next steps (before next report)
- Desarrollo: corregir M1-M4 con su prueba; después L1-L5. L6 y L7 antes del modo real.
- QA: volver a revisar y correr la suite completa.
- CEO: revisar los textos en el simulador (`/admin/whatsapp/simulador`). Ojo con M1 y M4 durante la revisión: los textos de cancelar en una emergencia y de los atajos van a cambiar.

## 7. Budget/cost impact (if any)
- Ninguno en simulación mientras no haya `ANTHROPIC_API_KEY` en la máquina (ver I1).
