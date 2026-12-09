"""Avisos por WhatsApp a propietarios e inquilinos (FASE_B §5).

Qué se avisa y a quién:

| Hecho | Destinatario | Plantilla |
|---|---|---|
| Ticket nuevo | propietario de la casa | `aura_ticket_nuevo` |
| Ticket de emergencia | propietario de la casa | `aura_emergencia` |
| Mensaje del inquilino | propietario | `aura_mensaje_inquilino` |
| Mensaje del propietario | inquilino | `aura_mensaje_propietario` |
| Comentario del propietario | inquilino que reportó | `aura_comentario_ticket` |
| Cambio de estado | inquilino que reportó | `aura_estado_ticket` |
| Documento nuevo en el expediente | la otra parte de la casa | `aura_documento_nuevo` |

Tres reglas para todo el módulo:

1. **Solo a quien tiene un vínculo activo y sigue activo.** Sin vínculo no se
   envía nada: el aviso es una comodidad, el registro está en la plataforma.
2. **Nunca rompe la acción que lo dispara.** Cada función atrapa todo y
   devuelve `False`. El comentario del propietario ya se guardó cuando se
   intenta avisar; que Meta esté caída no puede convertirlo en un error 500.
3. **Cada aviso queda en la bitácora con el objeto al que se refiere**
   (`object_type`/`object_id`). Es lo que permite que una respuesta que cita
   el aviso llegue al ticket o al mensaje correcto.
"""
from __future__ import annotations

import functools
import logging
from typing import Optional

from .models import (
    MaintenanceTicket,
    Message,
    Property,
    TicketPriorityEnum,
    User,
)
from .scoping import active_lease_of, owner_of_property

log = logging.getLogger("aura.notificaciones")


def _seguro(fn):
    @functools.wraps(fn)
    def envoltura(db, *args, **kwargs) -> bool:
        try:
            return bool(fn(db, *args, **kwargs))
        except Exception:  # noqa: BLE001 — regla 2 del módulo
            log.exception("Aviso de WhatsApp fallido en %s", fn.__name__)
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
            return False
    return envoltura


def _destino(db, user: Optional[User]):
    """El teléfono vinculado de alguien activo, o `None`."""
    from .whatsapp import vinculo

    from .mockmode import tenant_module_enabled

    if user is None or not getattr(user, "is_active", False):
        return None
    # Con el módulo de inquilinos apagado, la superficie del inquilino está
    # apagada también por WhatsApp: ni se le atiende ni se le avisa.
    if _rol(user) == "tenant" and not tenant_module_enabled():
        return None
    v = vinculo.vinculo_activo_de_usuario(db, user.id)
    return v.phone_e164 if v else None


def _rol(user) -> str:
    rol = getattr(user, "role", None)
    return getattr(rol, "value", rol)


def _resumen(texto: str, n: int = 160) -> str:
    texto = " ".join((texto or "").split())
    return texto if len(texto) <= n else texto[: n - 1] + "…"


def _detalle_emergencia(titulo: str, descripcion: str) -> str:
    """Título y descripción sin repetir lo mismo dos veces.

    En un reporte rápido por WhatsApp el título sale del propio texto del
    inquilino (a veces recortado con «…»), así que «título: descripción»
    producía «Huele a gas: Huele a gas». Si la descripción ya contiene al
    título, basta con la descripción.
    """
    titulo = " ".join((titulo or "").split())
    descripcion = " ".join((descripcion or "").split())
    if not descripcion:
        return titulo
    base = titulo.rstrip("…").rstrip()
    if not base or descripcion.lower().startswith(base.lower()):
        return descripcion
    return f"{titulo}: {descripcion}"


@_seguro
def notificar_ticket_nuevo(db, ticket: MaintenanceTicket) -> bool:
    from .whatsapp import cliente

    owner = owner_of_property(db, ticket.property_id)
    tel = _destino(db, owner)
    if not tel:
        return False
    prop = db.get(Property, ticket.property_id)
    casa = prop.title if prop else "tu propiedad"
    if ticket.priority == TicketPriorityEnum.emergencia:
        detalle = _detalle_emergencia(ticket.title, ticket.description)
        cliente.enviar_plantilla(db, tel, "aura_emergencia",
                                 [casa, ticket.public_ref, _resumen(detalle, 300)],
                                 user_id=owner.id, object_type="ticket",
                                 object_id=ticket.id, kind="aviso_emergencia")
    else:
        prioridad = ticket.priority.value if ticket.priority else "media"
        cliente.enviar_plantilla(db, tel, "aura_ticket_nuevo",
                                 [ticket.public_ref, casa, prioridad, _resumen(ticket.title)],
                                 user_id=owner.id, object_type="ticket",
                                 object_id=ticket.id, kind="aviso_ticket")
    return True


@_seguro
def notificar_mensaje(db, mensaje: Message) -> bool:
    """Avisa al destinatario de un `Message`, sea propietario o inquilino."""
    from .whatsapp import cliente

    destinatario = db.get(User, mensaje.recipient_user_id)
    tel = _destino(db, destinatario)
    if not tel:
        return False
    remitente = db.get(User, mensaje.sender_user_id)
    rol = _rol(destinatario)
    if rol == "owner":
        # La casa: la del propio mensaje si la trae; si no, la del
        # arrendamiento activo del remitente, con el MISMO criterio que usa el
        # bot (`active_lease_of`). En ambos casos tiene que ser una casa de
        # este propietario: nunca se nombra la casa de otra cuenta.
        prop = db.get(Property, mensaje.property_id) if mensaje.property_id else None
        if prop is None:
            lease = active_lease_of(db, remitente)
            prop = db.get(Property, lease.property_id) if lease else None
        if prop is not None and prop.owner_id != destinatario.id:
            prop = None
        cliente.enviar_plantilla(
            db, tel, "aura_mensaje_inquilino",
            [remitente.name if remitente else "Tu inquilino",
             prop.title if prop else "sin casa asignada",
             _resumen(mensaje.body, 600)],
            user_id=destinatario.id, object_type="message", object_id=mensaje.id,
            kind="aviso_mensaje")
        return True
    if rol == "tenant":
        cliente.enviar_plantilla(
            db, tel, "aura_mensaje_propietario", [_resumen(mensaje.body, 600)],
            user_id=destinatario.id, object_type="message", object_id=mensaje.id,
            kind="aviso_mensaje")
        return True
    return False


def _inquilino_del_ticket(db, ticket: MaintenanceTicket, actor_id: Optional[int]):
    """Quien reportó, salvo que sea quien hizo el cambio (no se avisa a sí mismo)."""
    if ticket.reported_by_user_id == actor_id:
        return None
    u = db.get(User, ticket.reported_by_user_id)
    return u if u is not None and _rol(u) == "tenant" else None


@_seguro
def notificar_comentario(db, ticket: MaintenanceTicket, texto: str,
                         actor_id: Optional[int]) -> bool:
    from .whatsapp import cliente

    inquilino = _inquilino_del_ticket(db, ticket, actor_id)
    tel = _destino(db, inquilino)
    if not tel or not (texto or "").strip():
        return False
    cliente.enviar_plantilla(db, tel, "aura_comentario_ticket",
                             [ticket.public_ref, _resumen(texto, 600)],
                             user_id=inquilino.id, object_type="ticket",
                             object_id=ticket.id, kind="aviso_comentario")
    return True


@_seguro
def notificar_cambio_estado(db, ticket: MaintenanceTicket, actor_id: Optional[int]) -> bool:
    from .tablero import etiqueta
    from .whatsapp import cliente

    inquilino = _inquilino_del_ticket(db, ticket, actor_id)
    tel = _destino(db, inquilino)
    if not tel:
        return False
    cliente.enviar_plantilla(db, tel, "aura_estado_ticket",
                             [ticket.public_ref, _resumen(ticket.title, 80),
                              etiqueta(ticket.status)],
                             user_id=inquilino.id, object_type="ticket",
                             object_id=ticket.id, kind="aviso_estado")
    return True


@_seguro
def notificar_documento(db, doc, autor: User, destinatario: User, prop: Property,
                        mensaje: Optional[Message] = None) -> bool:
    """Avisa a la otra parte de que hay un documento nuevo en el expediente.

    Quién es «la otra parte» lo decide `documentos_servicio` (D-038): si sube
    el inquilino, el propietario de la casa; si el propietario liga el
    documento a un contrato, solo el inquilino de ESE contrato (y solo si
    sigue activo); un documento «Solo para mí» no avisa a nadie. Aquí solo se
    comprueba que el destinatario tenga un vínculo activo.

    El aviso se cuelga del `Message` de la bandeja cuando lo hay, no del
    documento: así, si la persona responde deslizando el aviso, su respuesta
    llega como contestación a ese mensaje, por el camino que ya existe.
    """
    from .documentos_servicio import etiqueta_categoria
    from .whatsapp import cliente

    tel = _destino(db, destinatario)
    if not tel:
        return False
    if mensaje is not None:
        tipo, ident = "message", mensaje.id
    else:
        tipo, ident = "shared_document", doc.id
    cliente.enviar_plantilla(
        db, tel, "aura_documento_nuevo",
        [autor.name if autor else "Alguien", etiqueta_categoria(doc.category),
         prop.title if prop else "tu casa"],
        user_id=destinatario.id, object_type=tipo, object_id=ident,
        kind="aviso_documento")
    return True
