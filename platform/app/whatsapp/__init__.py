"""Canal de WhatsApp de la plataforma (Fase B · D-036).

WhatsApp es un **canal**, no un segundo sistema: lo que entra por aquí se
convierte en los mismos `MaintenanceTicket`, `Message` y `TicketEvent` que
crea la web. Especificación: `docs/whatsapp/FASE_B_AGENTE.md`.

- `cliente.py`  — envío, descarga de fotos, firma del webhook y transporte.
- `vinculo.py`  — códigos de vinculación, alta y baja de teléfonos.
- `bot.py`      — la conversación (máquina de estados).
"""
