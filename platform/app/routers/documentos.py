"""Pantallas del expediente compartido (MODULO_DOCUMENTOS.md §4).

Inquilino: `/inquilino/documentos`. Propietario: `/owner/documentos`. Todo
acceso a una fila pasa por `scoping.scoped_shared_documents` /
`get_scoped_shared_document_or_404`: un documento de otra casa, de otra
cuenta, de otro contrato o privado del propietario responde 404 al
inquilino, igual que uno que no existe (D-038).

El propietario ve cada casa en tres secciones: «Inquilino actual» (una por
contrato activo), «Solo para mí» e «Inquilinos anteriores» (agrupado por
contrato terminado). Al subir elige a dónde va; el contrato elegido se valida
en servidor.

Las descargas son SIEMPRE `attachment`, con `octet-stream`, `nosniff` y
`sandbox`, igual que los comprobantes (ver `docstore.py`): un PDF abierto
dentro de la plataforma correría con su mismo origen.
"""
from __future__ import annotations

import os
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from .. import docstore, documentos_servicio as servicio
from ..db import get_db
from ..models import Lease, LeaseStatusEnum, Property, SharedDocument, User
from ..scoping import (active_lease_of, assert_can_assign_property, get_scoped_shared_document_or_404,
                       owned_properties, scoped_leases, scoped_shared_documents)
from ..security import audit

router = APIRouter(tags=["documentos"], include_in_schema=False)


def _uno(archivos: Optional[List[UploadFile]]) -> UploadFile:
    """El único archivo de la subida, o 400.

    La pantalla tiene dos formularios —«Elegir archivo» y «Tomar foto» (D-037)—
    y cada uno manda UN archivo en el campo `archivo`. Si llega más de uno
    (una petición armada a mano, o un navegador que junte los dos) no se
    adivina cuál quería: no se guarda ninguno y se pide subir de uno en uno.
    """
    reales = [a for a in (archivos or []) if a is not None and a.filename]
    if not reales:
        raise HTTPException(status_code=400, detail="Elige un archivo o toma una foto.")
    if len(reales) > 1:
        raise HTTPException(status_code=400,
                            detail="Sube un archivo a la vez. No se guardó ninguno.")
    return reales[0]


def _leer(archivo: UploadFile) -> bytes:
    # Un byte de más para distinguir «justo en el tope» de «pasado».
    return archivo.file.read(docstore.MAX_DOC_BYTES + 1)


def _arrendamiento_inquilino(db: Session, user: User):
    """El arrendamiento activo, solo si quien entra ES inquilino.

    `_require_tenant` deja pasar al admin para dar soporte, y para un admin
    `active_lease_of` devolvería el arrendamiento activo más reciente de
    CUALQUIER cuenta: subiría documentos al expediente de una casa ajena. El
    admin ve aquí «sin arrendamiento»; su vista completa es la de propietario.
    """
    if getattr(user.role, "value", user.role) != "tenant":
        return None
    return active_lease_of(db, user)


def _autores(db: Session, docs) -> dict:
    ids = {d.uploaded_by_user_id for d in docs} | {d.withdrawn_by_user_id for d in docs
                                                   if d.withdrawn_by_user_id}
    return {u.id: u for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}


def _descargar(request: Request, db: Session, user: User, doc_id: int):
    doc = get_scoped_shared_document_or_404(db, user, doc_id)
    # Retirado: sus bytes ya no están. Mismo 404 que cualquier otro caso.
    if doc.withdrawn_at is not None or not doc.stored_path:
        raise HTTPException(status_code=404, detail="Documento no encontrado")
    ruta = docstore.ruta_absoluta(doc.stored_path)
    if not os.path.exists(ruta):
        raise HTTPException(status_code=404, detail="Documento no encontrado")
    audit(db, request, "shared_document.download", actor=user,
          object_type="shared_document", object_id=doc.id)
    return FileResponse(
        ruta,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{docstore.sanear_nombre(doc.file_name)}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        },
    )


# --- Inquilino ---------------------------------------------------------------


def _tenant_flash(request: Request, kind: str, message: str) -> None:
    request.session["tenant_docs_flash"] = {"kind": kind, "message": message}


@router.get("/inquilino/documentos", response_class=HTMLResponse)
def inquilino_documentos(request: Request, db: Session = Depends(get_db)):
    from .tenant import _ctx, _require_tenant, templates, unread_counts

    user, resp = _require_tenant(request, db)
    if resp:
        return resp
    lease = _arrendamiento_inquilino(db, user)
    prop = db.get(Property, lease.property_id) if lease else None
    # Solo su contrato (D-038). El alcance ya lo garantiza; el filtro por
    # `lease_id` es para que, con dos contratos activos, cada pantalla muestre
    # el expediente del que nombra.
    docs = (scoped_shared_documents(db, user)
            .filter(SharedDocument.lease_id == lease.id)
            .order_by(SharedDocument.id.desc()).all()) if prop else []
    return templates.TemplateResponse(
        request=request, name="tenant_documentos.html",
        context=_ctx(request, user, active="documentos", prop=prop, docs=docs,
                     autores=_autores(db, docs), categorias=servicio.CATEGORIAS,
                     etiqueta=servicio.etiqueta_categoria,
                     max_mb=docstore.MAX_DOC_BYTES // (1024 * 1024),
                     flash=request.session.pop("tenant_docs_flash", None),
                     **unread_counts(db, user)),
    )


@router.post("/inquilino/documentos")
def inquilino_subir(request: Request, db: Session = Depends(get_db),
                    category: str = Form("otro"),
                    archivo: Optional[List[UploadFile]] = File(None),
                    csrf_token: str = Form("")):
    from .tenant import _require_tenant

    user, resp = _require_tenant(request, db)
    if resp:
        return resp
    # La casa sale del arrendamiento activo, nunca del formulario.
    lease = _arrendamiento_inquilino(db, user)
    if lease is None:
        raise HTTPException(status_code=404, detail="No encontrado")
    prop = db.get(Property, lease.property_id)
    try:
        uno = _uno(archivo)
        servicio.guardar(db, user=user, prop=prop, categoria=category, datos=_leer(uno),
                         nombre=uno.filename, source="web", request=request)
        _tenant_flash(request, "ok", "Documento guardado. Tu propietario ya puede verlo.")
    except HTTPException as exc:
        if exc.status_code != 400:
            raise
        _tenant_flash(request, "error", str(exc.detail))
    return RedirectResponse(url="/inquilino/documentos", status_code=302)


@router.get("/inquilino/documentos/{doc_id}/descargar")
def inquilino_descargar(doc_id: int, request: Request, db: Session = Depends(get_db)):
    from .tenant import _require_tenant

    user, resp = _require_tenant(request, db)
    if resp:
        return resp
    return _descargar(request, db, user, doc_id)


@router.post("/inquilino/documentos/{doc_id}/retirar")
def inquilino_retirar(doc_id: int, request: Request, db: Session = Depends(get_db),
                      motivo: str = Form(""), csrf_token: str = Form("")):
    from .tenant import _require_tenant

    user, resp = _require_tenant(request, db)
    if resp:
        return resp
    doc = get_scoped_shared_document_or_404(db, user, doc_id)
    if doc.withdrawn_at is not None:
        raise HTTPException(status_code=404, detail="Documento no encontrado")
    # El documento ya es visible para esta persona, así que decirle que no
    # puede retirarlo no revela nada que no supiera.
    if not servicio.puede_retirar(user, doc):
        _tenant_flash(request, "error", "Solo puedes retirar los documentos que subiste tú.")
        return RedirectResponse(url="/inquilino/documentos", status_code=302)
    try:
        servicio.retirar(db, doc=doc, user=user, motivo=motivo, request=request)
        _tenant_flash(request, "ok", "Documento retirado. Queda constancia de que existió.")
    except HTTPException as exc:
        _tenant_flash(request, "error", str(exc.detail))
    return RedirectResponse(url="/inquilino/documentos", status_code=302)


# --- Propietario -------------------------------------------------------------


def _owner_flash(request: Request, kind: str, message: str) -> None:
    request.session["owner_flash"] = {"kind": kind, "message": message}


def _fecha_fin(lease: Lease):
    """Fecha de fin para mostrar: la más tardía entre la pactada y la real
    (mismo criterio que la conservación). `None` si no hay ninguna."""
    from ..conservacion import fin_de_contrato

    return fin_de_contrato(lease)


def _grupos_por_casa(db: Session, props, docs) -> list:
    """Arma, por casa, las tres secciones de D-038.

    - `actuales`: una entrada por contrato ACTIVO de la casa, con sus docs.
    - `privados`: «Solo para mí» (y las filas sin clasificar, que se tratan
      igual: solo las ve el propietario).
    - `anteriores`: una entrada por contrato ya no activo, con nombre del
      inquilino y fechas. Un `lease_id` que no es de esta casa (dato
      corrupto) también cae aquí, como «contrato no identificado», para que
      el propietario lo vea y nunca se mezcle con el inquilino actual.
    """
    por_casa = {p.id: [] for p in props}
    for d in docs:
        if d.property_id in por_casa:
            por_casa[d.property_id].append(d)
    ids_props = list(por_casa)
    contratos = ({l.id: l for l in db.query(Lease).filter(Lease.property_id.in_(ids_props)).all()}
                 if ids_props else {})
    ids_inq = {l.tenant_id for l in contratos.values()}
    inquilinos = ({u.id: u for u in db.query(User).filter(User.id.in_(ids_inq)).all()}
                  if ids_inq else {})

    grupos = []
    for p in props:
        activos = sorted((l for l in contratos.values()
                          if l.property_id == p.id and l.status == LeaseStatusEnum.active),
                         key=lambda l: l.id, reverse=True)
        actuales = {l.id: {"lease": l, "inquilino": inquilinos.get(l.tenant_id), "docs": []}
                    for l in activos}
        privados, anteriores = [], {}
        for d in por_casa[p.id]:
            if d.scope != servicio.ALCANCE_CONTRATO or not d.lease_id:
                privados.append(d)
                continue
            if d.lease_id in actuales:
                actuales[d.lease_id]["docs"].append(d)
                continue
            l = contratos.get(d.lease_id)
            if l is not None and l.property_id != p.id:
                l = None
            g = anteriores.setdefault(d.lease_id, {
                "lease": l, "inquilino": inquilinos.get(l.tenant_id) if l else None,
                "fin": _fecha_fin(l) if l else None, "docs": []})
            g["docs"].append(d)
        grupos.append({
            "prop": p,
            "actuales": list(actuales.values()),
            "privados": privados,
            # El contrato más reciente primero.
            "anteriores": [anteriores[k] for k in sorted(anteriores, reverse=True)],
        })
    return grupos


@router.get("/owner/documentos", response_class=HTMLResponse)
def propietario_documentos(request: Request, db: Session = Depends(get_db),
                           propiedad: str = "", retirados: str = ""):
    from .owner_portal import _ctx, _nav_badges, _require_owner, templates

    user, resp = _require_owner(request, db)
    if resp:
        return resp
    props = owned_properties(db, user).order_by(Property.title).all()
    # Con una sola casa no hay nada que elegir: queda seleccionada.
    if not propiedad and len(props) == 1:
        propiedad = str(props[0].id)
    casa = next((p for p in props if propiedad == str(p.id)), None)
    q = scoped_shared_documents(db, user, include_withdrawn=bool(retirados))
    if casa is not None:
        # Filtro de comodidad dentro de lo ya acotado.
        q = q.filter(SharedDocument.property_id == casa.id)
    elif propiedad:
        # Una casa ajena o inexistente: lista vacía, igual que una sin nada.
        q = q.filter(SharedDocument.id.is_(None))
    docs = q.order_by(SharedDocument.id.desc()).all()
    visibles = [casa] if casa is not None else ([] if propiedad else props)
    # Para subir: los contratos activos de la casa elegida («Para el inquilino
    # actual»). Sin contrato activo esa opción no aparece.
    destinos = []
    if casa is not None:
        for l in servicio.arrendamientos_activos(db, casa.id):
            inq = db.get(User, l.tenant_id)
            destinos.append({"lease_id": l.id, "nombre": inq.name if inq else "inquilino"})
    return templates.TemplateResponse(
        request=request, name="owner_documentos.html",
        context=_ctx(user, request, active="documentos", **_nav_badges(db, user),
                     props=props, casa=casa, destinos=destinos,
                     grupos=_grupos_por_casa(db, visibles, docs),
                     autores=_autores(db, docs), propiedad=propiedad,
                     retirados=bool(retirados), categorias=servicio.CATEGORIAS,
                     etiqueta=servicio.etiqueta_categoria,
                     max_mb=docstore.MAX_DOC_BYTES // (1024 * 1024)),
    )


def _volver_owner(propiedad) -> RedirectResponse:
    destino = "/owner/documentos"
    if str(propiedad or "").isdigit():
        destino += f"?propiedad={propiedad}"
    return RedirectResponse(url=destino, status_code=302)


#: Un id de contrato tiene como mucho 9 dígitos ASCII: cabe en un entero de
#: SQLite sin desbordar y sobra para cualquier volumen real.
MAX_DIGITOS_ID = 9


def _destino_owner(db: Session, user: User, prop: Property, destino: str) -> Optional[Lease]:
    """A dónde va lo que sube el propietario (D-038). Valida en servidor.

    - `privado` → `None` («Solo para mí»).
    - el id de un contrato → ese contrato, que tiene que ser suyo (si no,
      404, como todo lo ajeno), ACTIVO, de ESA casa y de ESA cuenta (si no,
      400 con mensaje: es suyo, decirle que ya no vale no revela nada).
    - vacío o cualquier otra cosa → 400: hay que elegir, no se adivina.
    - algo que parece un número pero no es un id posible (dígitos Unicode
      como «²» o «١», o demasiados dígitos) → el mismo 404 que un contrato
      inexistente. B1 de QA: `"²".isdigit()` es `True` pero `int("²")` lanza,
      y 23 dígitos desbordan SQLite; los dos daban 500.
    """
    destino = (destino or "").strip()
    if destino == servicio.ALCANCE_PRIVADO or destino == "privado":
        return None
    if not destino.isdigit():
        raise HTTPException(status_code=400,
                            detail="Elige para quién es el documento: tu inquilino actual o solo para ti.")
    if not (destino.isascii() and len(destino) <= MAX_DIGITOS_ID):
        raise HTTPException(status_code=404, detail="No encontrado")
    lease = scoped_leases(db, user).filter(Lease.id == int(destino)).first()
    if lease is None:
        raise HTTPException(status_code=404, detail="No encontrado")
    if not servicio.contrato_valido_para(db, lease, prop):
        raise HTTPException(
            status_code=400,
            detail=("Ese contrato ya no está vigente en esta casa. Recarga la página y "
                    "elige otra vez para quién es el documento."))
    return lease


@router.post("/owner/documentos")
def propietario_subir(request: Request, db: Session = Depends(get_db),
                      property_id: int = Form(...), category: str = Form("otro"),
                      destino: str = Form(""),
                      archivo: Optional[List[UploadFile]] = File(None),
                      csrf_token: str = Form("")):
    from .owner_portal import _require_owner

    user, resp = _require_owner(request, db)
    if resp:
        return resp
    # 404 si la casa no es suya, antes de leer un solo byte.
    prop = assert_can_assign_property(db, user, property_id)
    try:
        # El contrato también se valida antes de leer el archivo; uno ajeno
        # sale de aquí con 404 (no es un 400 y no se atrapa abajo).
        lease = _destino_owner(db, user, prop, destino)
        uno = _uno(archivo)
        servicio.guardar(db, user=user, prop=prop, categoria=category, datos=_leer(uno),
                         nombre=uno.filename, source="web", request=request, lease=lease)
        if lease is not None:
            inq = db.get(User, lease.tenant_id)
            _owner_flash(request, "ok", f"Documento guardado en {prop.title}, para "
                                        f"{inq.name if inq else 'tu inquilino'}.")
        else:
            _owner_flash(request, "ok", f"Documento guardado en {prop.title}, solo para ti. "
                                        "Ningún inquilino lo ve.")
    except HTTPException as exc:
        if exc.status_code != 400:
            raise
        _owner_flash(request, "error", str(exc.detail))
    return _volver_owner(prop.id)


@router.get("/owner/documentos/{doc_id}/descargar")
def propietario_descargar(doc_id: int, request: Request, db: Session = Depends(get_db)):
    from .owner_portal import _require_owner

    user, resp = _require_owner(request, db)
    if resp:
        return resp
    return _descargar(request, db, user, doc_id)


@router.post("/owner/documentos/{doc_id}/retirar")
def propietario_retirar(doc_id: int, request: Request, db: Session = Depends(get_db),
                        motivo: str = Form(""), csrf_token: str = Form("")):
    from .owner_portal import _require_owner

    user, resp = _require_owner(request, db)
    if resp:
        return resp
    doc = get_scoped_shared_document_or_404(db, user, doc_id)
    if doc.withdrawn_at is not None:
        raise HTTPException(status_code=404, detail="Documento no encontrado")
    try:
        servicio.retirar(db, doc=doc, user=user, motivo=motivo, request=request)
        _owner_flash(request, "ok", "Documento retirado. Queda constancia de que existió.")
    except HTTPException as exc:
        _owner_flash(request, "error", str(exc.detail))
    return _volver_owner(doc.property_id)
