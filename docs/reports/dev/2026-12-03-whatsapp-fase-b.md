# Desarrollo — Reporte de estado

**Date:** 2026-12-03
**Reporting period:** sesión del 2026-12-03 (Fase B, D-036)
**Filed to:** Aura/Reports/Dev/2026-12-03.md

## 1. Status summary (3 lines max)
Overall: **On track**. El canal de WhatsApp de la plataforma está construido completo **en modo simulación**: vinculación, reporte guiado y con IA, emergencias, fotos, mensajes, respuestas del propietario citando avisos y simulador del administrador.
No hay ninguna llamada de red a Meta ni a Anthropic en simulación. Corregidos los 10 hallazgos de QA que se pidieron (M1-M4, L1, L3-L5, L7, I1), cada uno con su prueba: 1013 comprobaciones en 18 suites, todas en verde (antes 831 en 17).
Sin commit, en la rama `work/feedback-usuarios`. Para usarlo de verdad falta todo lo que no depende de Desarrollo (§9 de la especificación).

## 2. Completed since last report
- **Tablas nuevas** (`create_all`, sin migración): `whatsapp_links` (se revocan, nunca se borran; índice único parcial por teléfono activo), `whatsapp_link_codes` (código con HMAC, 10 min, un solo uso), `whatsapp_conversations` (estado + JSON, caduca a los 30 min), `whatsapp_messages` (bitácora con `wa_message_id` único para idempotencia; cuerpo solo en simulación). `TicketSourceEnum` gana `whatsapp`.
- **Creación de tickets compartida** (`app/tickets_servicio.py`): el formulario web y WhatsApp usan el mismo código (red de emergencias, folio, historial, fotos, bitácora, aviso al propietario). El formulario web se comporta igual que antes; sus pruebas siguen en verde. `uploads.py` gana `recodificar_foto` y `save_ticket_photo_bytes` con la misma validación, re-codificación y borrado de EXIF.
- **Paquete `app/whatsapp/`**: `cliente.py` (texto, hasta 3 botones, plantillas, descarga de fotos, firma `X-Hub-Signature-256` en tiempo constante, transporte simulado/real), `vinculo.py` (códigos `AURA-NNNNNN`, alta, baja, `BAJA`), `bot.py` (máquina de estados para inquilino y propietario).
- **Avisos** (`app/notificaciones.py`): ticket nuevo, emergencia y mensaje del inquilino al propietario; comentario, cambio de estado y mensaje del propietario al inquilino. Enganchados en el formulario web, en la ficha del ticket del propietario (comentar / en proceso / esperar / resolver / reabrir) y en las dos bandejas. Solo a quien tiene vínculo activo; un fallo nunca tumba la acción web.
- **Rutas** (`app/routers/whatsapp.py`): `GET/POST /webhooks/whatsapp` (exento de CSRF con justificación; firma obligatoria en modo real; responde 200 y procesa después), vincular y desvincular desde «Mis datos» del inquilino y del propietario, y **simulador** en `/admin/whatsapp/simulador` (solo administrador y solo en simulación; 404 en otro caso).
- **Suite nueva** `tests/test_whatsapp.py`: 182 comprobaciones (137 de la entrega inicial más las regresiones de QA).
- **Correcciones de la revisión de QA** (`docs/reports/qa/2026-12-03-whatsapp-fase-b.md`), cada una con su prueba de regresión:
  - **M1** — tras una emergencia, «cancelar» o «menú» cierran como «LISTO» y dicen que el reporte **ya se envió** al propietario y sigue abierto. Nunca dicen «sin enviar».
  - **M2** — el texto libre en la confirmación se suma a la descripción y pasa por la red de emergencias: si delata una emergencia, pasos de seguridad, prioridad emergencia y aviso al propietario.
  - **M3** — con `TENANT_MODULE_ENABLED=false` el bot no atiende inquilinos (responde «no disponible por ahora», con el 911) y no se les envían avisos. Los propietarios siguen. «BAJA» funciona igual.
  - **M4** — «reportar», «1» o «Reportar problema» solos no son la descripción; «reportar: se cayó el zoclo» sí arranca el reporte con «se cayó el zoclo».
  - **L1** — los pasos de seguridad salen **antes** de crear el ticket y avisar al propietario; el folio llega en un segundo mensaje. Si crear el ticket falla, el inquilino ya tiene los pasos.
  - **L3** — `AURA-NNNNNN` solo se toma como código si el teléfono no está vinculado o si el mensaje es solo el código (con un saludo como mucho).
  - **L4** — una cabecera de firma no ASCII da 401, no 500.
  - **L5** — cada entrada y cada mensaje del lote se procesan aislados, con registro; la tarea en segundo plano nunca deja escapar una excepción.
  - **L7** — un solo criterio de arrendamiento para el bot y los avisos (`scoping.active_lease_of`: activo y más reciente). Un aviso nunca nombra una casa que no sea del propietario que lo recibe.
  - **I1** — en simulación el bot **no llama a Anthropic** aunque haya `ANTHROPIC_API_KEY`; hace falta `WHATSAPP_MOCK_ALLOW_AI=1` (exactamente «1»). Sin eso, el plan «+» usa el flujo guiado. Documentado en `bot.py` y en `platform/.env.example`.

## 3. In progress
- Nada a medias. Falta la nueva verificación de QA y la aprobación de textos por el CEO en el simulador (cambiaron los de cancelar tras una emergencia, el de módulo apagado y los pasos de seguridad, que ahora son dos mensajes).

## 4. Blockers
Nada bloquea a Desarrollo. Para encender el canal real hace falta (§9 de la especificación):
1. Número nuevo que no esté registrado en ninguna app de WhatsApp.
2. Cuenta de Meta Business verificada, app de Meta y número en la Cloud API.
3. Las seis plantillas de abajo aprobadas por Meta.
4. Dirección pública HTTPS para el webhook (Infra + CEO; la plataforma no está publicada y Fly está suspendida).
5. Llave de Claude con tope mensual, si se quiere IA en los planes «+».
6. Visto bueno de Legal (D-016) y mención de Meta como encargado en el aviso de privacidad.

**Pendiente de Desarrollo antes del modo real** (hallazgos de QA que se dejaron documentados a propósito):
- **L6 — Purga de conversaciones abandonadas.** En modo real, el texto de un reporte que nadie terminó se queda en `whatsapp_conversations.data` hasta que ese teléfono vuelva a escribir: la caducidad de 30 min solo se aplica al recibir el siguiente mensaje. Hay que vaciar `data` de las conversaciones caducadas (en una purga periódica o al arrancar). Las fotos en espera ya se purgan a las 24 h; el texto no.
- **L2 — Freno de intentos con mensajes simultáneos.** El tope de 5 códigos fallidos por teléfono y hora se puede rebasar un poco con peticiones concurrentes (QA midió 7-8 en lugar de 5), y no hay tope global. No es explotable en la práctica (10^6 códigos, 10 min de vida), pero conviene contar todo mensaje con forma de código y añadir un tope global.

## 5. Decisions awaiting the CEO
- **Emergencia sin botón de confirmación.** La especificación pide crear el ticket solo al confirmar (§2.4) y avisar de una emergencia sin esperar (§2.6). No caben juntas: un aviso sin ticket no tiene folio ni se puede responder. Se construyó así: **ante palabras de emergencia el ticket se crea de inmediato**, se mandan los pasos de seguridad y se avisa al propietario; lo que llegue después se añade a ese ticket.
  - Opción A (construida): ticket inmediato. Costo: un falso positivo («la estufa de gas no prende») crea un ticket de emergencia.
  - Opción B: avisar sin ticket y crearlo al confirmar. Costo: el propietario recibe un aviso que no puede responder ni rastrear.
  - Recomendación: A.
- **Botón «Escribir al dueño».** Meta limita los botones a 20 caracteres y «Escribir al propietario» tiene 23. ¿«Escribir al dueño», «Mensaje al dueño» u otro?
- **Aprobar los textos** en el simulador antes de someter las plantillas.

## 6. Next steps (before next report)
- Nueva verificación de QA de las correcciones.
- Antes del modo real: L6 (purga de `data`) y L2 (freno de intentos).
- Someter las plantillas a Meta cuando exista la cuenta (paso del CEO; textos abajo).
- Cuando haya dirección HTTPS: configurar las cinco variables `WHATSAPP_*` (Infra) y probar el saludo del webhook.

## 7. Budget/cost impact (if any)
- Ninguno en simulación. En real: las conversaciones de servicio iniciadas por la persona no tienen costo en Meta; las plantillas de utilidad fuera de la ventana de 24 h sí lo tienen (tarifa por mensaje de Meta para México). La IA solo corre en planes «+» y bajo el tope mensual existente (`AI_MONTHLY_BUDGET_USD`).

---

## Anexo A — Plantillas que el CEO debe someter a Meta

Las seis son de categoría **Utilidad (UTILITY)**, idioma **español (México), `es_MX`**. El texto exacto vive en `platform/app/whatsapp/cliente.py` (`PLANTILLAS`); si cambia ahí, hay que volver a someterlo.

| Nombre | Para quién | Cuerpo | Ejemplo de variables (lo pide Meta) |
|---|---|---|---|
| `aura_ticket_nuevo` | Propietario | Nuevo reporte {{1}} en {{2}}.<br>Prioridad: {{3}}.<br>{{4}}<br><br>Para comentar en el reporte, responde deslizando este mensaje. | TCK-2026-0012 · Casa Palmas · media · Gotea la llave del lavabo |
| `aura_emergencia` | Propietario | EMERGENCIA reportada en {{1}} (reporte {{2}}):<br>{{3}}<br><br>Tu inquilino ya recibió los pasos de seguridad. Comunícate con él cuanto antes. Para comentar en el reporte, responde deslizando este mensaje. | Casa Palmas · TCK-2026-0013 · Huele a gas en la cocina |
| `aura_mensaje_inquilino` | Propietario | Mensaje de tu inquilino {{1}} ({{2}}):<br>«{{3}}»<br><br>Para contestarle, responde deslizando este mensaje. | Ana López · Casa Palmas · ¿Puedo pasar a dejar la renta el lunes? |
| `aura_mensaje_propietario` | Inquilino | Tu propietario te escribió:<br>«{{1}}»<br><br>Para contestarle, responde deslizando este mensaje. | El jueves pasa el plomero entre 10 y 12. |
| `aura_comentario_ticket` | Inquilino | Hay un comentario nuevo en tu reporte {{1}}:<br>«{{2}}»<br><br>Para contestar, responde deslizando este mensaje. | TCK-2026-0012 · Mañana a las 10 va el plomero. |
| `aura_estado_ticket` | Inquilino | Tu reporte {{1}} ({{2}}) ahora está: {{3}}.<br><br>Puedes ver el detalle en la plataforma. | TCK-2026-0012 · Gotea la llave del lavabo · En progreso |

## Anexo B — Desviaciones y decisiones de diseño

- **Emergencia:** ver §5.
- **Plan para la IA:** se mira en la cuenta **de la casa** (`Property.account_id`) y, si falta, en la del inquilino. La web mira la cuenta del inquilino; normalmente coinciden, pero el criterio de la casa es el que describe el propio comentario de `tenant.py`.
- **Código con HMAC y no SHA-256 simple:** con un millón de códigos posibles un hash sin llave se invierte al instante. Además, **cinco intentos fallidos por teléfono y hora**; después ni un código válido entra.
- **El administrador no puede vincular WhatsApp:** su alcance es toda la plataforma y WhatsApp no tiene segundo factor.
- **Un usuario, un teléfono:** vincular otro revoca el anterior (motivo `reemplazado`). Un teléfono vinculado a otra persona activa se rechaza.
- **Avisos siempre como plantilla**, dentro o fuera de la ventana de 24 h: el comportamiento no depende de cuándo escribió la persona.
- **En simulación no se muestra el enlace `wa.me`** aunque haya número (candado 6); se muestra el código y se remite al simulador.
- **Añadido sin pedirse:** acuses de entrega de Meta (enviado / entregado / leído / fallido) actualizan la bitácora; el simulador puede emitir códigos de vinculación para no tener que entrar como cada persona; las fotos en espera de reportes abandonados se purgan a las 24 h; el inquilino también puede responder citando un aviso de su ticket (queda como comentario).
- **Texto suelto en el menú:** una foto o un texto con palabras de emergencia arrancan un reporte sin tocar el botón. Para esa decisión se busca la palabra completa («gasto» no cuenta como «gas»); dentro del reporte se aplica la red de `ai_agent` sin cambios, con su búsqueda por subcadena.
- **Auditoría sin petición HTTP:** `security.audit` acepta `request=None` (IP vacía, `via=whatsapp` en `meta`).

## Anexo C — Para QA y para Legal

- **Hallazgo previo, no introducido aquí:** al aprobar una cotización, `cotizaciones.py` escribe en el historial del ticket «Cotización aprobada: proveedor (importe)». El inquilino ve ese historial en su ficha. Los avisos de WhatsApp **no** lo reenvían (solo se avisa de comentarios hechos con «Comentar»), pero en la web el importe es visible para el inquilino.
- **Avisos dentro de la petición web:** en modo real, el envío a Meta ocurre dentro de la petición del propietario, con tope de 8 s. No rompe nada si falla, pero puede hacerla lenta si Meta tarda.
- **Datos en tránsito (Legal):** durante un reporte, el texto del inquilino vive en `whatsapp_conversations.data` hasta que se crea o cancela el ticket (se vacía al terminar). Si el reporte se abandona, se queda hasta que el teléfono vuelva a escribir (L6, pendiente). En modo real, el cuerpo de los mensajes no se guarda en la bitácora. Las variables de las plantillas (nombre del inquilino, casa, texto del mensaje) viajan a Meta: es lo que debe cubrir la mención en el aviso de privacidad.
- **Descarga real de fotos** (`_descarga_live`) está escrita pero no se ejerce en pruebas: solo se verifica que nunca se invoca en simulación.
- `docs/PENDIENTES.md` apareció modificado durante la sesión sin que Desarrollo lo tocara; no se editó para no pisar ese cambio.

## Anexo D — Pruebas

| Suite | Antes | Después |
|---|---|---|
| test_acceso | 81 | 81 |
| test_cuentas | 50 | 50 |
| test_e1 | 27 | 27 |
| test_e14 | 151 | 151 |
| test_e2 | 25 | 25 |
| test_e8 | 22 | 22 |
| test_fiscal | 94 | 94 |
| test_inbox | 21 | 21 |
| test_migrate | 31 | 31 |
| test_owner_dashboard | 57 | 57 |
| test_owner_portal | 62 | 62 |
| test_proveedores | 60 | 60 |
| test_scoping | 27 | 27 |
| test_sessions | 24 | 24 |
| test_sso | 25 | 25 |
| test_tenant | 33 | 33 |
| test_ui | 41 | 41 |
| **test_whatsapp (nueva)** | — | **182** |
| **Total** | **831 (17 suites)** | **1013 (18 suites)** |

Cómo probarlo en local: `cd platform && .venv/Scripts/python -m uvicorn app.main:app --reload`, entrar como administrador, menú **General → Simulador de WhatsApp**, generar un código para una persona de prueba, abrir un teléfono `+52 555 0100 0001` y enviar el código como texto.
