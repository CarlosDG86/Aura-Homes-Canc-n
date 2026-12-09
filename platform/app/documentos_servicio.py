"""Expediente compartido por casa: propietario ↔ inquilino (MODULO_DOCUMENTOS.md).

Un solo lugar para «cómo entra un documento al expediente», por la misma razón
que `tickets_servicio`: dos copias de las reglas acaban divergiendo, y aquí las
reglas son de aislamiento y de datos personales sensibles (una INE, un
comprobante de domicilio).

Desde D-037 **solo la web sube documentos**: WhatsApp contesta con el enlace a
«Documentos» y no guarda nada. `source="whatsapp"` queda en `FUENTES` porque
hay filas anteriores que lo llevan. La conservación (5 años desde el fin del
contrato) vive en `conservacion.py`.

## Por qué es un módulo aparte de `documents`

`documents` guarda los comprobantes fiscales del propietario, y
`scoping.scoped_documents` impide a propósito que el inquilino vea uno solo.
El expediente tiene la regla contraria —todo lo que hay en él lo ven las dos
partes—, así que vive en su propia tabla (`shared_documents`) con su propia
función de alcance. Un documento fiscal nunca aparece aquí ni al revés: no hay
ninguna consulta que cruce las dos tablas.

## Reglas

- La casa sale del servidor: del arrendamiento activo del inquilino, o de una
  propiedad del propietario validada por `scoping`. Nunca de un campo libre.
- PDF, JPG y PNG por bytes; nada de XML aquí (en el área fiscal sí).
- 5 MB por archivo y 100 documentos activos por casa.
- Retirar no borra la fila: queda quién, cuándo y por qué. Los bytes sí se
  borran, igual que con los comprobantes.
- Cada alta avisa a la otra parte: en la bandeja de la plataforma y, si tiene
  WhatsApp vinculado, por plantilla. El aviso nunca tumba la subida.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import HTTPException

from . import docstore
from .models import Lease, LeaseStatusEnum, Message, Property, SharedDocument, User
from .scoping import active_lease_of, owner_of_property
from .security import audit

#: Categorías [CEO]: clave estable en la base, etiqueta para mostrar. La clave
#: es texto validado y no un Enum, por la misma razón que los planes: añadir
#: una categoría no debe exigir tocar la base.
CATEGORIAS = {
    "contrato": "Contrato",
    "identificacion": "Identificación",
    "poliza": "Póliza o seguro",
    "recibo": "Recibo de pago",
    "reglamento": "Reglamento",
    "acta": "Acta de entrega",
    "otro": "Otro",
}

#: Documentos activos por casa [CEO].
MAX_POR_CASA = int(os.environ.get("SHARED_DOCS_MAX_PER_PROPERTY", "100"))

FUENTES = ("web", "whatsapp")

log = logging.getLogger("aura.documentos")


def etiqueta_categoria(clave: Optional[str]) -> str:
    return CATEGORIAS.get(clave or "", "Otro")


def _ahora() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def activos_de_casa(db, property_id: int) -> int:
    return (db.query(SharedDocument)
            .filter(SharedDocument.property_id == property_id,
                    SharedDocument.withdrawn_at.is_(None))
            .count())


def activos_de_casa_en_transaccion(db, property_id: int) -> int:
    """El mismo conteo, con nombre propio: es el que decide de verdad (ver
    `guardar`). Separado para que una prueba pueda simular la carrera
    saltándose solo el aviso temprano."""
    return (db.query(SharedDocument)
            .filter(SharedDocument.property_id == property_id,
                    SharedDocument.withdrawn_at.is_(None))
            .count())


def _arrendamientos_activos(db, property_id: int) -> List[Lease]:
    """Arrendamientos activos de una casa, para elegir a quién avisar.

    Consulta por `property_id` de una casa que el llamador YA validó con
    `scoping`; no es un filtro de pertenencia, es «quién vive aquí».
    """
    return (db.query(Lease)
            .filter(Lease.property_id == property_id,
                    Lease.status == LeaseStatusEnum.active)
            .order_by(Lease.id.desc())
            .all())


def guardar(db, *, user: User, prop: Property, categoria: str, datos: bytes,
            nombre: Optional[str], source: str = "web", request=None) -> SharedDocument:
    """Valida, guarda y avisa. `prop` ya viene validada por quien llama.

    Lanza `HTTPException(400)` con un mensaje concreto si el archivo no sirve
    o la casa está llena: quien sube tiene que poder corregirlo solo.
    """
    if categoria not in CATEGORIAS:
        categoria = "otro"
    if source not in FUENTES:
        source = "web"
    if activos_de_casa(db, prop.id) >= MAX_POR_CASA:
        raise HTTPException(
            status_code=400,
            detail=(f"El expediente de esta casa ya tiene {MAX_POR_CASA} documentos. "
                    "Retira alguno que ya no haga falta antes de subir otro."))

    meta = docstore.guardar_bytes_expediente(datos, prop.id, nombre)

    rol = getattr(getattr(user, "role", None), "value", None)
    if rol == "tenant":
        lease = active_lease_of(db, user)
    else:
        activos = _arrendamientos_activos(db, prop.id)
        lease = activos[0] if activos else None

    doc = SharedDocument(
        property_id=prop.id,
        lease_id=lease.id if lease and lease.property_id == prop.id else None,
        account_id=prop.account_id,
        category=categoria,
        source=source,
        uploaded_by_user_id=user.id,
        created_at=_ahora(),
        **meta,
    )
    db.add(doc)
    db.flush()
    # Segundo conteo, DENTRO de la transacción que ya insertó. El primero
    # (arriba) solo sirve para avisar pronto; con dos subidas simultáneas las
    # dos lo pasan. Aquí no: el INSERT ya tomó el candado de escritura de
    # SQLite, así que otra subida que cuente ahora espera a que esta termine y
    # ve su fila. Si la suma pasa del tope, esta se deshace entera.
    if activos_de_casa_en_transaccion(db, prop.id) > MAX_POR_CASA:
        db.rollback()
        docstore.borrar_bytes(meta["stored_path"])
        raise HTTPException(
            status_code=400,
            detail=(f"El expediente de esta casa ya tiene {MAX_POR_CASA} documentos. "
                    "Retira alguno que ya no haga falta antes de subir otro."))
    db.commit()
    db.refresh(doc)
    audit(db, request, "shared_document.upload", actor=user, object_type="shared_document",
          object_id=doc.id, meta=f"property={prop.id} category={categoria} via={source}")
    avisar_otra_parte(db, doc, user, prop)
    return doc


def avisar_otra_parte(db, doc: SharedDocument, autor: User, prop: Property) -> None:
    """Aviso en la bandeja y, si hay vínculo, por WhatsApp. Nunca lanza.

    En la bandeja va como un `Message` del autor: es exactamente lo que pasó
    («fulano subió esto»), queda registrado y aparece con los contadores de no
    leídos que ya existen, sin inventar un segundo sistema de avisos.
    """
    from . import notificaciones

    try:
        rol = getattr(getattr(autor, "role", None), "value", None)
        if rol == "tenant":
            destinatarios = [owner_of_property(db, prop.id)]
        else:
            destinatarios = [db.get(User, l.tenant_id) for l in _arrendamientos_activos(db, prop.id)]
        etiqueta = etiqueta_categoria(doc.category)
        for d in destinatarios:
            if d is None or d.id == autor.id:
                continue
            m = Message(
                sender_user_id=autor.id, recipient_user_id=d.id, property_id=prop.id,
                subject="Documento nuevo",
                body=(f"Subí «{doc.file_name}» ({etiqueta}) al expediente de {prop.title}. "
                      "Está en «Documentos»."),
            )
            db.add(m)
            db.commit()
            db.refresh(m)
            # `notificar_documento` ya atrapa todo; el try de fuera cubre la
            # bandeja, que también es aviso y tampoco puede tumbar la subida.
            notificaciones.notificar_documento(db, doc, autor, d, prop, mensaje=m)
    except Exception:  # noqa: BLE001 — el aviso no puede tumbar la subida
        log.exception("Aviso de documento nuevo fallido (doc %s)", doc.id)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass


def retirar(db, *, doc: SharedDocument, user: User, motivo: str, request=None) -> None:
    """Retira un documento: deja de mostrarse, la fila se queda.

    Los permisos (quién puede retirar qué) los decide quien llama; aquí solo
    se exige el motivo y se deja constancia.
    """
    motivo = (motivo or "").strip()
    if not motivo:
        raise HTTPException(status_code=400, detail="Escribe por qué retiras el documento.")
    if doc.withdrawn_at is not None:
        return
    if doc.stored_path:
        docstore.borrar_bytes(doc.stored_path)
    doc.withdrawn_at = _ahora()
    doc.withdrawn_by_user_id = user.id
    doc.withdrawn_reason = motivo[:300]
    db.commit()
    audit(db, request, "shared_document.withdraw", actor=user, object_type="shared_document",
          object_id=doc.id, meta=f"property={doc.property_id}")


def puede_retirar(user: User, doc: SharedDocument) -> bool:
    """[CEO] El propietario (y el admin) retiran cualquiera de su casa; el
    inquilino, solo los que subió él. `doc` ya pasó por el alcance."""
    rol = getattr(getattr(user, "role", None), "value", None)
    if rol in ("owner", "admin"):
        return True
    return doc.uploaded_by_user_id == user.id
