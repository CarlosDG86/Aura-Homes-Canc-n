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
El expediente es lo que se comparte con el inquilino, así que vive en su
propia tabla (`shared_documents`) con su propia función de alcance. Un
documento fiscal nunca aparece aquí ni al revés: no hay ninguna consulta que
cruce las dos tablas.

## D-038: cada documento es de un contrato o privado del propietario

- Lo que sube un **inquilino** queda en su contrato activo en esa casa
  (`scope="contrato"`). Sin contrato activo no puede subir.
- Lo que sube el **propietario** va a donde él elija: al contrato activo de
  esa casa («Para el inquilino actual») o «Solo para mí»
  (`scope="privado_propietario"`, sin `lease_id`). El contrato se valida aquí
  otra vez aunque la ruta ya lo haya hecho: activo, de ESA casa y de ESA
  cuenta.
- No existe un documento «de la casa» para todos los inquilinos sucesivos.

## Reglas

- La casa sale del servidor: del arrendamiento activo del inquilino, o de una
  propiedad del propietario validada por `scoping`. Nunca de un campo libre.
- PDF, JPG y PNG por bytes; nada de XML aquí (en el área fiscal sí).
- 5 MB por archivo. Tope de 100 documentos activos por contrato y otros 100
  «Solo para mí» por casa (CEO, 2026-12-09); cada expediente cuenta aparte.
- Retirar no borra la fila: queda quién, cuándo y por qué. Los bytes sí se
  borran, igual que con los comprobantes.
- Cada alta avisa a la otra parte: en la bandeja de la plataforma y, si tiene
  WhatsApp vinculado, por plantilla. El aviso nunca tumba la subida. Un
  documento «Solo para mí» no avisa a nadie; uno ligado a un contrato avisa
  solo al inquilino de ESE contrato.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import HTTPException

from . import docstore
from .models import Lease, LeaseStatusEnum, Message, Property, SharedDocument, User
from .scoping import owner_of_property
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

#: Documentos activos por expediente (D-038, ajuste del CEO 2026-12-09): 100
#: por CONTRATO, y 100 «Solo para mí» por casa, aparte. Lo de un contrato no
#: cuenta para otro ni para lo privado, y al revés. Los retirados no cuentan
#: (igual que antes). Se puede cambiar con `SHARED_DOCS_MAX_PER_EXPEDIENTE`;
#: `SHARED_DOCS_MAX_PER_PROPERTY` se respeta como nombre anterior.
MAX_POR_EXPEDIENTE = int(os.environ.get("SHARED_DOCS_MAX_PER_EXPEDIENTE")
                         or os.environ.get("SHARED_DOCS_MAX_PER_PROPERTY") or "100")

FUENTES = ("web", "whatsapp")

#: Alcances (D-038). Texto estable en la base.
ALCANCE_CONTRATO = "contrato"
ALCANCE_PRIVADO = "privado_propietario"
ALCANCES = (ALCANCE_CONTRATO, ALCANCE_PRIVADO)

log = logging.getLogger("aura.documentos")


def etiqueta_categoria(clave: Optional[str]) -> str:
    return CATEGORIAS.get(clave or "", "Otro")


def _ahora() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _consulta_expediente(db, property_id: int, lease_id: Optional[int]):
    """Documentos activos (no retirados) de UN expediente.

    - Con `lease_id`: los del contrato (`scope = contrato`, ese `lease_id`,
      esa casa). Nada de otro contrato ni de lo privado.
    - Sin `lease_id`: los «Solo para mí» de la casa. Una fila aún sin
      clasificar (`scope` NULL) se trata como privada, igual que en el
      alcance: nunca cuenta contra el tope de un inquilino.
    """
    from sqlalchemy import or_

    q = db.query(SharedDocument).filter(SharedDocument.property_id == property_id,
                                        SharedDocument.withdrawn_at.is_(None))
    if lease_id is not None:
        return q.filter(SharedDocument.scope == ALCANCE_CONTRATO,
                        SharedDocument.lease_id == lease_id)
    return q.filter(or_(SharedDocument.scope.is_(None),
                        SharedDocument.scope != ALCANCE_CONTRATO))


def activos_en_expediente(db, property_id: int, lease_id: Optional[int]) -> int:
    """Aviso temprano del tope (antes de escribir bytes)."""
    return _consulta_expediente(db, property_id, lease_id).count()


def activos_en_expediente_en_transaccion(db, property_id: int, lease_id: Optional[int]) -> int:
    """El mismo conteo, con nombre propio: es el que decide de verdad (ver
    `guardar`). Separado para que una prueba pueda simular la carrera
    saltándose solo el aviso temprano."""
    return _consulta_expediente(db, property_id, lease_id).count()


def arrendamientos_activos(db, property_id: int) -> List[Lease]:
    """Arrendamientos activos de una casa («inquilino actual»).

    Consulta por `property_id` de una casa que el llamador YA validó con
    `scoping`; no es un filtro de pertenencia, es «quién vive aquí». Puede
    haber más de uno (cuartos rentados por separado): cada uno es un
    expediente aparte (D-038).
    """
    return (db.query(Lease)
            .filter(Lease.property_id == property_id,
                    Lease.status == LeaseStatusEnum.active)
            .order_by(Lease.id.desc())
            .all())


def contrato_valido_para(db, lease: Optional[Lease], prop: Property) -> bool:
    """¿`lease` es un contrato ACTIVO de ESA casa y de ESA cuenta? (D-038).

    La cuenta se mira por la casa del contrato: un contrato de otra casa ya
    falla antes, pero si un dato corrupto dejara dos casas con el mismo id de
    cuenta cruzado, la comparación explícita lo atrapa igual.
    """
    if lease is None or lease.property_id != prop.id:
        return False
    if lease.status != LeaseStatusEnum.active:
        return False
    casa = db.get(Property, lease.property_id)
    return casa is not None and casa.account_id == prop.account_id


def _contrato_del_inquilino(db, user: User, prop: Property) -> Optional[Lease]:
    """El contrato activo de este inquilino en ESTA casa, o `None`."""
    return (db.query(Lease)
            .filter(Lease.tenant_id == user.id,
                    Lease.property_id == prop.id,
                    Lease.status == LeaseStatusEnum.active)
            .order_by(Lease.id.desc())
            .first())


def guardar(db, *, user: User, prop: Property, categoria: str, datos: bytes,
            nombre: Optional[str], source: str = "web", request=None,
            lease: Optional[Lease] = None) -> SharedDocument:
    """Valida, guarda y avisa. `prop` ya viene validada por quien llama.

    A dónde va (D-038):
    - inquilino: SIEMPRE a su contrato activo en `prop`; `lease` se ignora.
      Sin contrato activo ahí, 404 (es lo mismo que «esta casa no es tuya»).
    - propietario o administrador: a `lease` si viene (tiene que ser el
      contrato activo de ESA casa y cuenta; si no, 400 y no se guarda nada),
      o «Solo para mí» si `lease` es `None`.

    Lanza `HTTPException(400)` con un mensaje concreto si el archivo no sirve
    o la casa está llena: quien sube tiene que poder corregirlo solo.
    """
    if categoria not in CATEGORIAS:
        categoria = "otro"
    if source not in FUENTES:
        source = "web"

    rol = getattr(getattr(user, "role", None), "value", None)
    if rol == "tenant":
        lease = _contrato_del_inquilino(db, user, prop)
        if lease is None:
            raise HTTPException(status_code=404, detail="No encontrado")
    elif lease is not None and not contrato_valido_para(db, lease, prop):
        raise HTTPException(
            status_code=400,
            detail=("Ese contrato ya no está vigente en esta casa. Recarga la página y "
                    "elige otra vez para quién es el documento."))
    alcance = ALCANCE_CONTRATO if lease is not None else ALCANCE_PRIVADO

    lease_id = lease.id if lease is not None else None
    if activos_en_expediente(db, prop.id, lease_id) >= MAX_POR_EXPEDIENTE:
        raise HTTPException(status_code=400, detail=_mensaje_tope(rol, lease_id))

    meta = docstore.guardar_bytes_expediente(datos, prop.id, nombre)

    doc = SharedDocument(
        property_id=prop.id,
        lease_id=lease.id if lease is not None else None,
        scope=alcance,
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
    # ve su fila. Si la suma pasa del tope, esta se deshace entera. Se cuenta
    # solo ESTE expediente (el contrato, o lo privado de la casa): el candado
    # es de toda la base, así que la carrera queda cubierta igual.
    if activos_en_expediente_en_transaccion(db, prop.id, lease_id) > MAX_POR_EXPEDIENTE:
        db.rollback()
        docstore.borrar_bytes(meta["stored_path"])
        raise HTTPException(status_code=400, detail=_mensaje_tope(rol, lease_id))
    db.commit()
    db.refresh(doc)
    audit(db, request, "shared_document.upload", actor=user, object_type="shared_document",
          object_id=doc.id,
          meta=(f"property={prop.id} category={categoria} via={source} scope={alcance}"
                + (f" lease={doc.lease_id}" if doc.lease_id else "")))
    avisar_otra_parte(db, doc, user, prop)
    return doc


def _mensaje_tope(rol: Optional[str], lease_id: Optional[int]) -> str:
    """El tope es por expediente (CEO, 2026-12-09). Al inquilino el número ya
    no le revela nada: cuenta solo los documentos de su contrato, que ve
    todos. Lo ajeno (otros contratos, lo privado) nunca entra en su cuenta."""
    if rol == "tenant":
        return (f"Tu expediente ya tiene {MAX_POR_EXPEDIENTE} documentos. Retira alguno "
                "de los que subiste, o pide a tu propietario que retire alguno.")
    if lease_id is not None:
        return (f"El expediente de este contrato ya tiene {MAX_POR_EXPEDIENTE} documentos. "
                "Retira alguno que ya no haga falta antes de subir otro.")
    return (f"Tus documentos «Solo para mí» de esta casa ya son {MAX_POR_EXPEDIENTE}. "
            "Retira alguno que ya no haga falta antes de subir otro.")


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
        elif doc.scope == ALCANCE_CONTRATO and doc.lease_id:
            # D-038: solo el inquilino de ESE contrato, y solo si sigue activo.
            lease = db.get(Lease, doc.lease_id)
            destinatarios = ([db.get(User, lease.tenant_id)]
                             if contrato_valido_para(db, lease, prop) else [])
        else:
            destinatarios = []  # «Solo para mí»: no hay a quién avisar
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
