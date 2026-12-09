# Fase B — Canal de WhatsApp de la plataforma (inquilinos y propietarios)

**Estado:** especificación del 2026-12-03 (D-036), **ajustada por D-037 el 2026-12-08** (solo
fotos de reportes, aviso de privacidad, conservación de 5 años). Se construye **en modo
simulación**; nada sale a Meta mientras `DATA_MODE=mock`.

## 1. Qué resuelve

| Quién | Qué hace por WhatsApp |
|---|---|
| **Inquilino** | Vincula su teléfono, reporta un problema (con fotos), consulta sus tickets, escribe a su propietario. **No sube documentos** (D-037): se le da el enlace a «Documentos» |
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
  `revoked_at`, `revoked_reason`, `privacy_notice_shown_at` (D-037: cuándo vio el aviso corto de
  privacidad; columna añadida con `_ensure_columnas_d037`). Nunca se borra: se revoca.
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

### 5.1 Solo fotos de un reporte (D-037)

- **Documentos:** un PDF (o cualquier documento) del inquilino o del propietario **no se descarga,
  no se guarda ni se deja en espera en disco**. El bot responde que los documentos van en la
  plataforma y da el enlace a «Documentos» de su rol: `PUBLIC_BASE_URL` + `/inquilino/documentos`
  o `/owner/documentos`; sin `PUBLIC_BASE_URL` (o si no es `http(s)://`), la ruta en palabras
  («entra a la plataforma → Documentos»). Un reporte en curso sigue donde iba.
- **Foto fuera de un reporte** (inquilino en el menú o escribiendo al propietario; cualquier foto
  del propietario): no se descarga ni se guarda. Al inquilino se le ofrece *Reportar problema* —
  puede ser un problema de la casa— y el enlace por si era un documento. Si el pie de foto delata
  una emergencia, el reporte arranca directo, como antes.
- **Dentro de un reporte** (incluida la emergencia) las fotos se reciben igual que siempre.
- La carpeta de espera (`whatsapp-pendientes`) y su purga siguen: ahora solo guardan fotos de
  reportes aún sin ticket. Una conversación que se quedó en un estado del flujo retirado vuelve al
  menú y lo que tenía apartado se borra.

### 5.2 Aviso corto de privacidad antes del primer archivo (D-037)

> **Texto pendiente de aprobación del CEO y del abogado.** Es la base que dio el CEO el 2026-12-08;
> el único cambio es la dirección: la página real del sitio es `/es/aviso-de-privacidad`
> (`/es/privacidad` no existe). Hoy el dominio está en «Próximamente» (D-035) y esa página no se
> sirve; además su texto actual habla del sitio, no de la plataforma.

«Antes de mandar fotos: las usamos solo para atender tu reporte, se guardan 5 años después de que
termine tu contrato y puedes pedir que las borremos. No mandes fotos de personas. Aviso completo:
aurahomes.com.mx/es/aviso-de-privacidad»

- **Cuándo:** en el mensaje de confirmación de la vinculación (inquilinos), y —si una persona
  vinculada nunca lo vio, como los vínculos anteriores a D-037— en la primera pregunta de un
  reporte, antes de que se le pidan fotos. Si una foto llega dentro de un reporte ya empezado sin
  que lo haya visto, va en la respuesta a esa foto.
- **Una vez por vínculo:** se anota en `whatsapp_links.privacy_notice_shown_at` y no se repite.
  Se anota solo si el mensaje que lo lleva salió (`enviado` o `simulado`); si el envío falla, se
  vuelve a mostrar en la siguiente ocasión.
  Quien vincula otro teléfono lo vuelve a ver en la confirmación.
- **La emergencia no espera:** los pasos de seguridad, el ticket y el aviso al propietario van
  primero; el aviso de privacidad sale después, en un mensaje aparte.
- **Propietarios:** no se les muestra; por WhatsApp no mandan ningún archivo.
- Cabe en los límites de Meta: con el saludo y el menú, el mensaje de botones queda bajo 1,024
  caracteres.

### 5.3 Conservación de las fotos de los tickets (D-037)

5 años contados desde que termina el contrato; pasado el plazo se borran los bytes y la fila de
`ticket_photos` se conserva con `purged_at` y `purged_reason = «conservación vencida (D-037)»`.
Ninguna pantalla, descarga ni paquete de exportación la muestra. Corre al arrancar
(`app/conservacion.py`), idempotente y sin poder tumbar el arranque; cada foto purgada queda en la
bitácora (`conservacion.purga`).

| Ticket | Plazo |
|---|---|
| **Abierto** | Nunca se purga |
| Reportado por un **inquilino** | 5 años desde el fin de su contrato más reciente en esa casa (renovaciones incluidas; con uno vigente ahí, nunca) (**supuesto a confirmar**) |
| Sin inquilino ni contrato (lo creó el propietario) | 5 años desde el cierre del ticket (**supuesto a confirmar**) |

El fin de un contrato es la más tardía entre la fecha pactada y la real de término (CEO,
2026-12-08). Un contrato aún vigente, o terminado sin ninguna fecha, no dispara nada. Aplica a
todas las fotos del ticket (las del inquilino y las de trabajo y cierre del propietario), y cada
foto se conserva además al menos 5 años desde su propia subida. «Hoy» es la fecha de Cancún.
**Con datos reales la purga está apagada** hasta que el abogado confirme el plazo
(`CONSERVACION_PURGA_ACTIVA`): solo hace un conteo en seco al arrancar.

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

### 7.1 Probar con teléfonos reales

Para probar el bot desde teléfonos de verdad (los del CEO y su equipo) **sin pasar a `live`**,
que exige el visto bueno de Legal. Apagado por omisión (CEO, 2026-12-08).

**Requisitos (todos):** `DATA_MODE=mock`; `WHATSAPP_MODO_PRUEBA=1`; `WHATSAPP_PRUEBA_NUMEROS`
con los números autorizados (E.164 separados por comas; `+52…` o `+521…`, los dos valen);
`WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_TOKEN` y `WHATSAPP_APP_SECRET`. Si falta cualquiera, el modo
no se activa y todo sigue simulado. **Se dice por qué:** el arranque escribe un WARNING en el log
con la causa exacta (o «ACTIVO con N número(s)»), y el simulador del administrador muestra el
mismo estado arriba de la página. Nunca se escriben los números.

**Qué hace:**
- Los mensajes a números de la lista **salen de verdad** por la Cloud API y se registran en
  `whatsapp_messages` como siempre (en simulación, con el texto). A cualquier otro número no sale
  nada: queda como `simulado`.
- Los webhooks entrantes se verifican con la firma como siempre. Los de números **fuera de la
  lista se ignoran** sin procesar (ni fila, ni conversación, ni respuesta). Ojo: con el modo
  activo, también los del rango reservado `+52 555 01XX XXXX` que lleguen por el webhook; el
  simulador del administrador no pasa por el webhook y sigue funcionando.
- Para las pruebas automáticas se usan números del rango reservado `+52 555 01XX XXXX` (también
  escritos con el «1», `+52 1 555 01XX XXXX`), y para «número de fuera» el rango de ficción
  `+44 7700 900xxx`; ninguno es una línea real.
- Un número de la lista **se puede vincular** a un usuario de prueba (en simulación, fuera del
  modo, solo se vincula el rango reservado).
- Las fotos se bajan de Meta **solo** si las mandó un número de la lista.
- La IA sigue apagada salvo `WHATSAPP_MOCK_ALLOW_AI=1`.
- México: Meta puede entregar el `wa_id` como `521XXXXXXXXXX` y aceptar envíos a
  `52XXXXXXXXXX`; la lista y los entrantes se normalizan igual (se quita el «1»), así que los dos
  formatos coinciden. Se envía a `52XXXXXXXXXX`.
- **Con `DATA_MODE=live` y `WHATSAPP_MODO_PRUEBA=1` la plataforma no arranca:** con datos reales
  todo sale a todos, y dejar la variable haría creer que los envíos siguen limitados.

**Pasos (CEO):**
1. En el `.env` local (nunca en el repositorio): las tres credenciales de Meta, el `APP_SECRET`,
   `WHATSAPP_MODO_PRUEBA=1` y `WHATSAPP_PRUEBA_NUMEROS=+52…` con su número.
2. En Meta, si el número de la app es el de prueba de Meta, agregar ese mismo teléfono como
   destinatario autorizado. El webhook necesita una dirección HTTPS pública (paso de Infra).
3. Arrancar en simulación, crear un inquilino de prueba, generar el código en «Mis datos» y
   mandarlo desde el teléfono.

**Limitaciones:** fuera de la ventana de 24 h Meta solo entrega plantillas aprobadas; los avisos
de la plataforma se envían como plantilla, así que sin plantillas aprobadas esos avisos fallan
(quedan como `error` en la bitácora). Los mensajes y el número del teléfono de prueba quedan en
la base de **simulación** (`platform-mock.db`), no en la real.

## 8. Configuración (variables de entorno)

| Variable | Para qué |
|---|---|
| `WHATSAPP_PHONE_NUMBER_ID` | Identificador del número en Meta |
| `WHATSAPP_TOKEN` | Token de acceso del sistema (nunca en el repositorio) |
| `WHATSAPP_APP_SECRET` | Verifica la firma de cada webhook |
| `WHATSAPP_VERIFY_TOKEN` | Para el saludo inicial del webhook |
| `WHATSAPP_DISPLAY_NUMBER` | El número que se muestra en el enlace de vinculación |
| `PUBLIC_BASE_URL` | Dirección pública de la plataforma; con ella el bot da el enlace completo a «Documentos» (D-037). Vacía: la ruta en palabras |
| `WHATSAPP_MODO_PRUEBA` / `WHATSAPP_PRUEBA_NUMEROS` | Modo de prueba con teléfonos reales (§7.1). Apagado por omisión |

Sin estas variables el canal queda apagado y la plataforma funciona igual.

## 9. Lo que no depende de Desarrollo

1. Número nuevo (SIM o línea que no esté registrada en ninguna app de WhatsApp).
2. Cuenta de Meta Business verificada, app de Meta y número dado de alta en la Cloud API.
3. Plantillas de utilidad aprobadas por Meta (Desarrollo entrega los textos).
4. Dirección pública HTTPS para el webhook (Infra + CEO; la plataforma no está publicada).
5. Llave de Claude con tope mensual (si se quiere IA en los planes «+»).
6. Visto bueno de Legal (D-016) y mención de Meta en el aviso de privacidad.
7. Aprobación del texto del aviso corto (§5.2) por el CEO y el abogado, y una página de aviso de
   privacidad de la plataforma publicada en la dirección que cita.

## 10. Fuera de alcance de esta fase

Grupos, notas de voz (se responde pidiendo texto), documentos de cualquier tipo (D-037: se suben
en la web), pagos, cotizaciones por WhatsApp, avisos a proveedores, y el número del sitio (D-036).
