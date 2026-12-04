"""Creación de tickets, compartida entre el formulario web y WhatsApp.

Antes vivía entera dentro de `routers/tenant.py::create_ticket`. Con dos
canales de entrada, tener dos copias de «cómo nace un ticket» era garantizar
que divergieran: el día que se añadiera un paso (la red de emergencias, el
aviso al propietario), uno de los dos canales lo tendría y el otro no.

Lo que hace, en este orden y para los dos canales por igual:

1. Normaliza categoría y prioridad (un valor desconocido degrada, no revienta).
2. Aplica la red de emergencias sobre el texto: puede SUBIR la prioridad a
   emergencia, jamás bajarla.
3. Crea el ticket sobre la casa **del arrendamiento**, que llega resuelto por
   el servidor. Nunca de lo que escriba la persona.
4. Folio legible, historial (`created`, `photo_added`), fotos re-codificadas.
5. Bitácora de auditoría y aviso al propietario.

El aviso va al final y no puede tumbar nada: el ticket ya está guardado, y un
fallo de WhatsApp no puede convertirse en un reporte perdido.
"""
from __future__ import annotations

from typing import Iterable, Optional, Sequence, Tuple

from .ai_agent import apply_emergency_safety_net
from .models import (
    MaintenanceTicket,
    TicketCategoryEnum,
    TicketEvent,
    TicketEventTypeEnum,
    TicketPhoto,
    TicketPriorityEnum,
    TicketSourceEnum,
    TicketStatusEnum,
)
from .security import audit
from .uploads import MAX_PHOTOS_PER_TICKET, save_ticket_photo, save_ticket_photo_bytes


def _categoria(valor) -> TicketCategoryEnum:
    try:
        return TicketCategoryEnum(valor)
    except ValueError:
        return TicketCategoryEnum.otro


def _prioridad(valor) -> TicketPriorityEnum:
    try:
        return TicketPriorityEnum(valor)
    except ValueError:
        return TicketPriorityEnum.media


def crear_ticket(
    db,
    *,
    reporter,
    lease,
    title: str,
    description: str = "",
    category: str = "otro",
    priority: str = "media",
    location_in_unit: str = "",
    source: TicketSourceEnum = TicketSourceEnum.form,
    fotos_upload: Iterable = (),
    fotos_bytes: Sequence[Tuple[bytes, Optional[str]]] = (),
    ai_summary: Optional[str] = None,
    ai_confidence: Optional[float] = None,
    request=None,
) -> MaintenanceTicket:
    """Crea el ticket completo. `lease` ya viene validado por quien llama.

    `fotos_upload` son `UploadFile` del formulario web; `fotos_bytes` son
    pares `(bytes, nombre)` descargados de WhatsApp. Ambos pasan por la misma
    validación y re-codificación de `uploads.py`, y comparten el tope de
    `MAX_PHOTOS_PER_TICKET`.

    Una foto inválida del formulario lanza `HTTPException(400)` después de
    guardar el ticket, exactamente como antes de la extracción: el formulario
    web depende de ese comportamiento. Las de WhatsApp ya llegan validadas.
    """
    cat = _categoria(category)
    pri = _prioridad(priority)

    # Red de seguridad: el texto puede delatar una emergencia aunque la
    # persona haya elegido "baja" en el desplegable.
    flags = apply_emergency_safety_net(f"{title} {description}",
                                       {"priority": pri.value, "is_emergency": False})
    if flags.get("is_emergency"):
        pri = TicketPriorityEnum.emergencia

    ticket = MaintenanceTicket(
        property_id=lease.property_id,
        lease_id=lease.id,
        reported_by_user_id=reporter.id,
        title=(title or "").strip()[:200],
        description=(description or "").strip() or None,
        category=cat,
        priority=pri,
        location_in_unit=(location_in_unit or "").strip()[:120] or None,
        created_via=source,
        status=TicketStatusEnum.open,
        ai_summary=ai_summary,
        ai_confidence=ai_confidence,
    )
    db.add(ticket)
    db.commit()
    db.refresh(ticket)
    ticket.public_ref = f"TCK-{ticket.created_at.year if ticket.created_at else 2026}-{ticket.id:04d}"

    via = " por WhatsApp" if source == TicketSourceEnum.whatsapp else ""
    db.add(TicketEvent(ticket_id=ticket.id, actor_user_id=reporter.id,
                       event_type=TicketEventTypeEnum.created,
                       to_status=TicketStatusEnum.open.value,
                       body=f"Ticket creado por {reporter.name}{via}"))

    saved = 0
    for up in fotos_upload or []:
        if not up or not up.filename:
            continue
        if saved >= MAX_PHOTOS_PER_TICKET:
            break
        meta = save_ticket_photo(up, ticket.id, uploaded_by_user_id=reporter.id)
        db.add(TicketPhoto(ticket_id=ticket.id, **meta))
        saved += 1
    for datos, nombre in fotos_bytes or []:
        if saved >= MAX_PHOTOS_PER_TICKET:
            break
        meta = save_ticket_photo_bytes(datos, ticket.id, uploaded_by_user_id=reporter.id,
                                       original_name=nombre)
        db.add(TicketPhoto(ticket_id=ticket.id, **meta))
        saved += 1
    if saved:
        db.add(TicketEvent(ticket_id=ticket.id, actor_user_id=reporter.id,
                           event_type=TicketEventTypeEnum.photo_added,
                           body=f"{saved} foto(s) adjuntada(s)"))
    db.commit()

    meta_audit = f"priority={pri.value} category={cat.value}"
    if source == TicketSourceEnum.whatsapp:
        meta_audit += " via=whatsapp"
    audit(db, request, "ticket.created", actor=reporter, object_type="ticket",
          object_id=ticket.id, meta=meta_audit)

    from . import notificaciones

    notificaciones.notificar_ticket_nuevo(db, ticket)
    return ticket
