"""Pantallas del expediente compartido (MODULO_DOCUMENTOS.md §4).

Inquilino: `/inquilino/documentos`. Propietario: `/owner/documentos`. Todo
acceso a una fila pasa por `scoping.scoped_shared_documents` /
`get_scoped_shared_document_or_404`: un documento de otra casa o de otra
cuenta responde 404, igual que uno que no existe.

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
from ..models import Property, SharedDocument, User
from ..scoping import (active_lease_of, assert_can_assign_property, get_scoped_shared_document_or_404,
                       owned_properties, scoped_shared_documents)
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
    docs = (scoped_shared_documents(db, user)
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


@router.get("/owner/documentos", response_class=HTMLResponse)
def propietario_documentos(request: Request, db: Session = Depends(get_db),
                           propiedad: str = "", retirados: str = ""):
    from .owner_portal import _ctx, _nav_badges, _require_owner, templates

    user, resp = _require_owner(request, db)
    if resp:
        return resp
    props = owned_properties(db, user).order_by(Property.title).all()
    q = scoped_shared_documents(db, user, include_withdrawn=bool(retirados))
    if propiedad.isdigit():
        # Filtro de comodidad dentro de lo ya acotado: una casa ajena da lista
        # vacía porque `scoped_shared_documents` ya la dejó fuera.
        q = q.filter(SharedDocument.property_id == int(propiedad))
    docs = q.order_by(SharedDocument.id.desc()).all()
    return templates.TemplateResponse(
        request=request, name="owner_documentos.html",
        context=_ctx(user, request, active="documentos", **_nav_badges(db, user),
                     props=props, prop_names={p.id: p.title for p in props},
                     docs=docs, autores=_autores(db, docs), propiedad=propiedad,
                     retirados=bool(retirados), categorias=servicio.CATEGORIAS,
                     etiqueta=servicio.etiqueta_categoria,
                     max_mb=docstore.MAX_DOC_BYTES // (1024 * 1024)),
    )


def _volver_owner(propiedad) -> RedirectResponse:
    destino = "/owner/documentos"
    if str(propiedad or "").isdigit():
        destino += f"?propiedad={propiedad}"
    return RedirectResponse(url=destino, status_code=302)


@router.post("/owner/documentos")
def propietario_subir(request: Request, db: Session = Depends(get_db),
                      property_id: int = Form(...), category: str = Form("otro"),
                      archivo: Optional[List[UploadFile]] = File(None),
                      csrf_token: str = Form("")):
    from .owner_portal import _require_owner

    user, resp = _require_owner(request, db)
    if resp:
        return resp
    # 404 si la casa no es suya, antes de leer un solo byte.
    prop = assert_can_assign_property(db, user, property_id)
    try:
        uno = _uno(archivo)
        servicio.guardar(db, user=user, prop=prop, categoria=category, datos=_leer(uno),
                         nombre=uno.filename, source="web", request=request)
        _owner_flash(request, "ok", f"Documento guardado en el expediente de {prop.title}.")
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
