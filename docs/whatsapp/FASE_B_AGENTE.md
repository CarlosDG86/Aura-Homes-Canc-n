# Fase B — Canal de WhatsApp de la plataforma (inquilinos y propietarios)

**Estado:** especificación del 2026-12-03 (D-036). Se construye **en modo simulación**; nada sale
a Meta mientras `DATA_MODE=mock`.

## 1. Qué resuelve

| Quién | Qué hace por WhatsApp |
|---|---|
| **Inquilino** | Vincula su teléfono, reporta un problema (con fotos), consulta sus tickets, escribe a su propietario |
| **Propietario** | Recibe al instante tickets nuevos, emergencias y mensajes; consulta pendientes; responde, y su respuesta queda en la plataforma |

El número es **nuevo y exclusivo de la plataforma** (D-036). El del sitio público no se toca.

## 2. Principios (no negociables)

1. **Todo queda registrado.** Un ticket creado por WhatsApp es el mismo `MaintenanceTicket`; un
   mensaje es el mismo `Message`; un comentario es el mismo `TicketEvent`. WhatsApp es un canal
   de entrada y salida, no un segundo sistema.
2. **El teléfono no da identidad por sí solo.** Un número solo actúa tras **vincularse** desde
   una sesión iniciada en la plataforma (código de un solo uso). Un número desconocido recibe una
   respuesta genérica, sin confirmar si existe cuenta alguna.
3. **Aislamiento por cuenta.** Cada lectura pasa por `scoping.py` con el usuario vinculado. Un
   folio ajeno y uno inexistente reciben exactamente la misma respuesta.
4. **El agente redacta; la plataforma ejecuta.** Se reutiliza `ai_agent.draft_ticket`. El ticket
   solo se crea cuando la persona confirma con un botón.
5. **Un plan nunca impide reportar.** El menú guiado (sin IA) funciona en **todos** los planes. La
   IA solo en los planes «+» (D-031). Sin llave, sin presupuesto o con la API caída, se cae al
   menú guiado.
6. **Emergencias primero.** Se aplica `apply_emergency_safety_net`. Una emergencia responde de
   inmediato con pasos de seguridad y avisa al propietario sin esperar a terminar el reporte.
7. **Simulación por código.** Con `DATA_MODE=mock` no hay ninguna llamada de red a Meta: todo
   mensaje saliente se escribe en la bitácora y nada más (candado 6 ampliado). Solo se vinculan
   teléfonos del rango de prueba `+52 555 01XX XXXX` (candado 3).

## 3. Piezas

| Archivo | Qué hace |
|---|---|
| `app/whatsapp/cliente.py` | Envío (texto, botones, plantillas), descarga de fotos, verificación de firma `X-Hub-Signature-256`. En simulación solo escribe en la bitácora |
| `app/whatsapp/bot.py` | Máquina de estados de la conversación (menú, reporte, mensaje, respuesta del propietario) |
| `app/whatsapp/vinculo.py` | Códigos de vinculación, alta y baja de teléfonos |
| `app/notificaciones.py` | Avisos al propietario (ticket nuevo, emergencia, mensaje) y al inquilino (comentario, cambio de estado) |
| `app/routers/whatsapp.py` | Webhook de Meta, pantallas de vinculación y el **simulador** del administrador |
| `app/tickets_servicio.py` | Creación de tickets compartida entre el formulario web y WhatsApp (se extrae de `tenant.py`) |

### Tablas nuevas

- `whatsapp_links` — `user_id`, `phone_e164` (único entre vínculos activos), `linked_at`,
  `revoked_at`, `revoked_reason`. Nunca se borra: se revoca.
- `whatsapp_link_codes` — `user_id`, `code_hash`, `expires_at` (10 min), `used_at`. El código se
  guarda con hash, como los tokens de recuperación.
- `whatsapp_conversations` — `phone_e164`, `user_id`, `state`, `data` (JSON), `updated_at`.
  Caduca tras 30 minutos sin actividad y vuelve al menú.
- `whatsapp_messages` — bitácora de entrada y salida: `direction`, `wa_message_id` (único, da
  **idempotencia** ante reintentos de Meta), `phone_e164`, `user_id`, `kind`, `object_type`,
  `object_id`, `status`, `error`, `created_at`. El cuerpo se guarda **solo en simulación**, igual
  que `outbox_emails`.

`TicketSourceEnum` gana el valor `whatsapp`.

## 4. Vinculación

1. En el perfil (inquilino o propietario): «Vincular WhatsApp». La plataforma genera un código
   `AURA-123456` y un enlace `wa.me/<número de la plataforma>?text=AURA-123456`.
2. La persona lo envía desde su teléfono. El webhook recibe el código, lo valida (no caducado, no
   usado) y vincula ese número a ese usuario. Responde con el menú.
3. Un número vinculado a otro usuario activo no se reasigna en silencio: se rechaza y se pide
   desvincularlo primero.
4. Desvincular: desde el perfil, o escribiendo **BAJA**. Un usuario dado de baja (`is_active`
   falso) deja de ser atendido aunque su vínculo siga.

## 5. Conversaciones

**Inquilino — menú** (botones): *Reportar problema* · *Mis tickets* · *Escribir al propietario*.

- **Reportar problema.** Con IA: conversación con `draft_ticket`, fotos incluidas, hasta que
  `ready=true`; se muestra el resumen con *Crear ticket* / *Cancelar*. Sin IA (o si falla): qué
  pasa → dónde → fotos (opcional, «LISTO» para terminar) → resumen y confirmación. La casa sale
  **del arrendamiento activo**, nunca de lo que escriba la persona.
- **Mis tickets.** Los últimos abiertos: folio, título y estado.
- **Escribir al propietario.** El siguiente texto se guarda como `Message` al propietario de su
  arrendamiento y se le avisa.

**Propietario — menú** (botones): *Pendientes* · *Ayuda*.

- **Avisos.** Ticket nuevo (folio, casa, prioridad, resumen), emergencia (marcada como tal) y
  mensaje de inquilino. Cada aviso se guarda en la bitácora con el objeto al que se refiere.
- **Responder.** Si el propietario contesta **citando** un aviso (respuesta deslizando el
  mensaje), su texto va a ese objeto: comentario en el ticket o mensaje al inquilino. Se le
  confirma a qué se envió. Sin cita, se le pide que cite el aviso o que escriba `TCK-AAAA-NNNN`
  y el texto.
- **Pendientes.** Tickets abiertos de sus casas, a través de `scoped_tickets`.

**Inquilino — avisos:** comentario del propietario en su ticket y cambio de estado.

## 6. Reglas de Meta que condicionan el diseño

- Dentro de las 24 h desde el último mensaje de la persona se puede responder libremente. Fuera
  de esa ventana solo con **plantillas aprobadas** por Meta: los avisos al propietario se envían
  como plantilla de categoría *utilidad*. Las plantillas se registran en Meta (paso del CEO).
- Los botones de respuesta son tres como máximo por mensaje.
- El webhook debe responder 200 rápido: el procesamiento corre después de responder.
- Meta reintenta entregas: se descartan los `wa_message_id` ya vistos.

## 7. Simulador del administrador

`/admin/whatsapp/simulador`, **solo en simulación**: el administrador elige un teléfono de prueba,
escribe como si fuera esa persona y ve la conversación completa (entrantes y salientes) tal como
la vería en WhatsApp. Es el mismo código que atiende el webhook; solo cambia el transporte. Sirve
para que el CEO apruebe los textos antes de que exista el número.

## 8. Configuración (variables de entorno)

| Variable | Para qué |
|---|---|
| `WHATSAPP_PHONE_NUMBER_ID` | Identificador del número en Meta |
| `WHATSAPP_TOKEN` | Token de acceso del sistema (nunca en el repositorio) |
| `WHATSAPP_APP_SECRET` | Verifica la firma de cada webhook |
| `WHATSAPP_VERIFY_TOKEN` | Para el saludo inicial del webhook |
| `WHATSAPP_DISPLAY_NUMBER` | El número que se muestra en el enlace de vinculación |

Sin estas variables el canal queda apagado y la plataforma funciona igual.

## 9. Lo que no depende de Desarrollo

1. Número nuevo (SIM o línea que no esté registrada en ninguna app de WhatsApp).
2. Cuenta de Meta Business verificada, app de Meta y número dado de alta en la Cloud API.
3. Plantillas de utilidad aprobadas por Meta (Desarrollo entrega los textos).
4. Dirección pública HTTPS para el webhook (Infra + CEO; la plataforma no está publicada).
5. Llave de Claude con tope mensual (si se quiere IA en los planes «+»).
6. Visto bueno de Legal (D-016) y mención de Meta en el aviso de privacidad.

## 10. Fuera de alcance de esta fase

Grupos, notas de voz (se responde pidiendo texto), documentos PDF, pagos, cotizaciones por
WhatsApp, avisos a proveedores, y el número del sitio (D-036).
