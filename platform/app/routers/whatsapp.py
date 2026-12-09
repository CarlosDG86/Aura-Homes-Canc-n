"""Rutas del canal de WhatsApp (Fase B · D-036).

Tres superficies:

1. **Webhook de Meta** (`/webhooks/whatsapp`). Sin sesión y exento de CSRF; su
   autenticación es la firma `X-Hub-Signature-256`. Responde 200 enseguida y
   procesa después: Meta reintenta si tarda, y cada reintento sería trabajo
   duplicado (la idempotencia lo descarta, pero mejor no provocarlo).
2. **Vincular y desvincular** desde el perfil del inquilino y del propietario.
3. **Simulador del administrador**, solo en simulación: escribe como si fuera
   un teléfono de prueba y ve la conversación completa. Usa exactamente el
   mismo `bot.procesar_payload` que el webhook; solo el transporte es otro.
"""
from __future__ import annotations

import hmac
import logging
import json
import os
import uuid
from typing import Optional

from fastapi import (APIRouter, BackgroundTasks, Depends, File, Form, HTTPException,
                     Request, UploadFile)
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from ..db import SessionLocal, get_db
from ..mockmode import MOCK_PHONE_RE, is_mock, template_context
from ..models import RoleEnum, User, WhatsAppLink, WhatsAppMessage
from ..security import audit, register_template_globals
from ..whatsapp import bot, cliente, vinculo
from .pages import _require_admin

router = APIRouter(tags=["whatsapp"], include_in_schema=False)
log = logging.getLogger("aura.whatsapp")

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
templates = Jinja2Templates(directory=os.path.join(APP_DIR, "templates"))
register_template_globals(templates)

#: Un aviso de Meta pesa unos pocos KB. Un cuerpo de un mega ya no es Meta.
MAX_CUERPO_WEBHOOK = 1_000_000


# --- Webhook -----------------------------------------------------------------


@router.get("/webhooks/whatsapp")
def webhook_verificar(request: Request):
    """Saludo de Meta al dar de alta el webhook: devuelve `hub.challenge`.

    Sin `WHATSAPP_VERIFY_TOKEN` configurado no se responde a nadie: un token
    vacío aceptaría cualquier saludo.
    """
    q = request.query_params
    esperado = cliente.verify_token()
    recibido = q.get("hub.verify_token") or ""
    if (q.get("hub.mode") == "subscribe" and esperado
            and hmac.compare_digest(recibido.encode("utf-8"), esperado.encode("utf-8"))):
        # text/plain + nosniff (cabeceras globales): el eco no puede
        # interpretarse como HTML aunque alguien meta etiquetas en el reto.
        return PlainTextResponse(q.get("hub.challenge") or "")
    return PlainTextResponse("No autorizado.", status_code=403)


def _procesar_en_segundo_plano(payload: dict) -> None:
    """Sesión propia: la de la petición ya se cerró cuando esto corre.

    Nada de aquí puede escapar sin registrarse: el webhook ya respondió 200,
    así que una excepción suelta sería un mensaje perdido sin rastro.
    `procesar_payload` ya aísla cada mensaje; esto es la última red.
    """
    db = SessionLocal()
    try:
        bot.procesar_payload(db, payload)
    except Exception:  # noqa: BLE001
        log.exception("Fallo al procesar un webhook de WhatsApp")
    finally:
        db.close()


@router.post("/webhooks/whatsapp")
async def webhook_recibir(request: Request, background: BackgroundTasks):
    cuerpo = await request.body()
    if len(cuerpo) > MAX_CUERPO_WEBHOOK:
        return PlainTextResponse("Demasiado grande.", status_code=413)

    secreto = cliente.app_secret()
    if secreto:
        if not cliente.verificar_firma(cuerpo, request.headers.get("x-hub-signature-256"), secreto):
            return PlainTextResponse("Firma inválida.", status_code=401)
    elif not is_mock():
        # En modo real, sin secreto no hay forma de saber que esto lo envía
        # Meta: cualquiera podría fabricar un mensaje «de» un inquilino.
        return PlainTextResponse("Canal sin configurar.", status_code=403)

    try:
        payload = json.loads(cuerpo or b"{}")
    except ValueError:
        return PlainTextResponse("JSON inválido.", status_code=400)
    if not isinstance(payload, dict):
        return PlainTextResponse("JSON inválido.", status_code=400)

    if cliente.modo_prueba_activo():
        payload = filtrar_modo_prueba(payload)
    background.add_task(_procesar_en_segundo_plano, payload)
    return PlainTextResponse("ok")


def filtrar_modo_prueba(payload: dict) -> dict:
    """Modo de prueba con teléfonos reales: solo pasa lo de números de la lista.

    Un mensaje (o acuse) de cualquier otro número se descarta aquí, antes de
    procesarlo: no deja fila, ni conversación, ni respuesta. Solo se cuenta
    en el log, sin el número.
    """
    descartados = 0
    for entry in payload.get("entry") or []:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes") or []:
            value = change.get("value") if isinstance(change, dict) else None
            if not isinstance(value, dict):
                continue
            for clave, campo in (("messages", "from"), ("statuses", "recipient_id")):
                lista = value.get(clave)
                if not isinstance(lista, list):
                    continue
                quedan = [x for x in lista if isinstance(x, dict)
                          and cliente.es_numero_prueba(str(x.get(campo) or ""))]
                descartados += len(lista) - len(quedan)
                value[clave] = quedan
            if isinstance(value.get("contacts"), list):
                value["contacts"] = [c for c in value["contacts"] if isinstance(c, dict)
                                     and cliente.es_numero_prueba(str(c.get("wa_id") or ""))]
    if descartados:
        log.info("Modo de prueba de WhatsApp: %d elementos de números fuera de la lista, "
                 "ignorados", descartados)
    return payload


# --- Vincular desde el perfil ------------------------------------------------


def _perfil_inquilino(request: Request, db: Session, user: User, codigo: Optional[str],
                      aviso: Optional[str] = None):
    from .tenant import _ctx, templates as t_templates

    return t_templates.TemplateResponse(
        request=request, name="tenant_profile.html",
        context=_ctx(request, user, saved=False, wa_aviso=aviso,
                     wa=vinculo.contexto_perfil(db, user, codigo)),
    )


def _perfil_propietario(request: Request, db: Session, user: User, codigo: Optional[str],
                        aviso: Optional[str] = None):
    from .owner_portal import _ctx, _nav_badges, templates as o_templates

    return o_templates.TemplateResponse(
        request=request, name="owner_profile.html",
        context=_ctx(user, active="profile", **_nav_badges(db, user), saved=False,
                     wa_aviso=aviso, wa=vinculo.contexto_perfil(db, user, codigo)),
    )


def _vincular(request: Request, db: Session, user: User, render):
    if not vinculo.puede_vincular(user):
        raise HTTPException(status_code=404, detail="No encontrado")
    codigo = vinculo.generar_codigo(db, user)
    audit(db, request, "whatsapp.codigo_emitido", actor=user, object_type="user",
          object_id=user.id)
    # Se pinta en la respuesta y no tras una redirección: así el código no
    # viaja en la cookie de sesión ni queda en el historial como URL.
    return render(request, db, user, codigo)


def _desvincular(request: Request, db: Session, user: User, render):
    if not vinculo.puede_vincular(user):
        raise HTTPException(status_code=404, detail="No encontrado")
    hubo = vinculo.desvincular_usuario(db, user.id, "perfil")
    if hubo:
        audit(db, request, "whatsapp.desvinculado", actor=user, object_type="user",
              object_id=user.id)
    return render(request, db, user, None,
                  "Tu WhatsApp quedó desvinculado." if hubo else "No había un WhatsApp vinculado.")


@router.post("/inquilino/whatsapp/vincular", response_class=HTMLResponse)
def inquilino_vincular(request: Request, db: Session = Depends(get_db),
                       csrf_token: str = Form("")):
    from .tenant import _require_tenant

    user, resp = _require_tenant(request, db)
    if resp:
        return resp
    return _vincular(request, db, user, _perfil_inquilino)


@router.post("/inquilino/whatsapp/desvincular", response_class=HTMLResponse)
def inquilino_desvincular(request: Request, db: Session = Depends(get_db),
                          csrf_token: str = Form("")):
    from .tenant import _require_tenant

    user, resp = _require_tenant(request, db)
    if resp:
        return resp
    return _desvincular(request, db, user, _perfil_inquilino)


@router.post("/owner/whatsapp/vincular", response_class=HTMLResponse)
def propietario_vincular(request: Request, db: Session = Depends(get_db),
                         csrf_token: str = Form("")):
    from .owner_portal import _require_owner

    user, resp = _require_owner(request, db)
    if resp:
        return resp
    return _vincular(request, db, user, _perfil_propietario)


@router.post("/owner/whatsapp/desvincular", response_class=HTMLResponse)
def propietario_desvincular(request: Request, db: Session = Depends(get_db),
                            csrf_token: str = Form("")):
    from .owner_portal import _require_owner

    user, resp = _require_owner(request, db)
    if resp:
        return resp
    return _desvincular(request, db, user, _perfil_propietario)


# --- Simulador del administrador ---------------------------------------------


def _admin_en_simulacion(request: Request, db: Session) -> User:
    """Doble puerta: administrador Y simulación. Si falla cualquiera, 404.

    404 y no redirección: fuera de simulación esta pantalla no existe, y a
    quien no es administrador no se le confirma que exista.
    """
    user = _require_admin(request, db)
    if user is None or not is_mock():
        raise HTTPException(status_code=404, detail="No encontrado")
    return user


def _telefono_de_prueba(crudo: str) -> Optional[str]:
    tel = cliente.normalizar_telefono(crudo)
    return tel if tel and MOCK_PHONE_RE.match(tel) else None


@router.get("/admin/whatsapp/simulador", response_class=HTMLResponse)
def simulador(request: Request, db: Session = Depends(get_db), tel: str = ""):
    admin = _admin_en_simulacion(request, db)
    telefono = _telefono_de_prueba(tel) if tel else None

    conocidos = set()
    for (p,) in db.query(WhatsAppLink.phone_e164).filter(WhatsAppLink.revoked_at.is_(None)).all():
        conocidos.add(p)
    for (p,) in db.query(WhatsAppMessage.phone_e164).distinct().all():
        conocidos.add(p)
    telefonos = sorted(p for p in conocidos if MOCK_PHONE_RE.match(p or ""))

    mensajes, vinculado = [], None
    if telefono:
        filas = (db.query(WhatsAppMessage).filter(WhatsAppMessage.phone_e164 == telefono)
                 .order_by(WhatsAppMessage.id.desc()).limit(200).all())
        for f in reversed(filas):
            try:
                meta = json.loads(f.meta) if f.meta else {}
            except ValueError:
                meta = {}
            mensajes.append({"fila": f, "botones": meta.get("botones") or [],
                             "lista": meta.get("lista"),
                             "plantilla": meta.get("plantilla"), "cita": meta.get("cita")})
        v = vinculo.vinculo_activo_de_telefono(db, telefono)
        vinculado = db.get(User, v.user_id) if v else None

    personas = (db.query(User)
                .filter(User.role.in_([RoleEnum.tenant, RoleEnum.owner]),
                        User.is_active.is_(True))
                .order_by(User.role, User.name).all())
    return templates.TemplateResponse(
        request=request, name="admin_whatsapp_simulador.html",
        context={"user": admin, "active": "wa-sim", **template_context(),
                 "modo_prueba": cliente.estado_modo_prueba(),
                 "flash": request.session.pop("wa_sim_flash", None),
                 "tel": telefono or "", "tel_crudo": tel, "telefonos": telefonos,
                 "mensajes": mensajes, "vinculado": vinculado, "personas": personas,
                 "canal_configurado": cliente.canal_configurado()},
    )


def _volver(tel: str) -> RedirectResponse:
    from urllib.parse import quote

    return RedirectResponse(url=f"/admin/whatsapp/simulador?tel={quote(tel or '')}",
                            status_code=302)


@router.post("/admin/whatsapp/simulador")
def simulador_enviar(request: Request, db: Session = Depends(get_db),
                     tel: str = Form(...), tipo: str = Form("texto"), texto: str = Form(""),
                     boton_id: str = Form(""), boton_titulo: str = Form(""),
                     contexto_id: str = Form(""),
                     foto: Optional[UploadFile] = File(None),
                     archivo: Optional[UploadFile] = File(None), csrf_token: str = Form("")):
    """Inyecta un mensaje como si llegara de Meta y lo procesa en el acto."""
    _admin_en_simulacion(request, db)
    telefono = _telefono_de_prueba(tel)
    if telefono is None:
        request.session["wa_sim_flash"] = {
            "kind": "error", "message": "Usa un teléfono de prueba: +52 555 01XX XXXX."}
        return _volver(tel)

    msg = {"from": telefono.lstrip("+"), "id": f"sim-in-{uuid.uuid4().hex}"}
    if tipo == "boton" and boton_id:
        msg.update(type="interactive", interactive={
            "type": "button_reply", "button_reply": {"id": boton_id[:256],
                                                     "title": boton_titulo[:20]}})
    elif tipo == "lista" and boton_id:
        # Una fila tocada en un mensaje de lista llega como `list_reply`.
        msg.update(type="interactive", interactive={
            "type": "list_reply", "list_reply": {"id": boton_id[:256],
                                                 "title": boton_titulo[:24]}})
    elif tipo == "documento":
        if archivo is None or not archivo.filename:
            request.session["wa_sim_flash"] = {"kind": "error", "message": "Elige un archivo."}
            return _volver(telefono)
        from ..docstore import MAX_DOC_BYTES

        # Se declara el tipo que diría Meta (el del navegador); el bot igual
        # decide por los bytes, como con un archivo real.
        mime = archivo.content_type or "application/octet-stream"
        media_id = cliente.registrar_media_simulada(archivo.file.read(MAX_DOC_BYTES + 1), mime)
        msg.update(type="document", document={"id": media_id, "mime_type": mime,
                                              "filename": (archivo.filename or "")[:200],
                                              "caption": texto[:1024]})
    elif tipo == "foto":
        if foto is None or not foto.filename:
            request.session["wa_sim_flash"] = {"kind": "error", "message": "Elige una foto."}
            return _volver(telefono)
        from ..uploads import MAX_BYTES

        media_id = cliente.registrar_media_simulada(foto.file.read(MAX_BYTES + 1),
                                                    foto.content_type or "image/jpeg")
        msg.update(type="image", image={"id": media_id, "mime_type": foto.content_type or "",
                                        "caption": texto[:1024]})
    elif tipo == "nota_voz":
        msg.update(type="audio", audio={"id": "sim-audio", "voice": True})
    else:
        if not texto.strip():
            return _volver(telefono)
        msg.update(type="text", text={"body": texto[:4096]})
    if contexto_id:
        msg["context"] = {"id": contexto_id[:128]}

    payload = {"object": "whatsapp_business_account",
               "entry": [{"id": "simulador", "changes": [{"field": "messages", "value": {
                   "messaging_product": "whatsapp", "messages": [msg]}}]}]}
    bot.procesar_payload(db, payload)
    return _volver(telefono)


@router.post("/admin/whatsapp/simulador/codigo")
def simulador_codigo(request: Request, db: Session = Depends(get_db),
                     user_id: int = Form(...), tel: str = Form(""),
                     csrf_token: str = Form("")):
    """Emite un código de vinculación para una persona de prueba.

    Atajo para aprobar textos sin tener que iniciar sesión como cada
    inquilino. Solo existe en simulación, igual que el resto del simulador.
    """
    admin = _admin_en_simulacion(request, db)
    persona = db.get(User, user_id)
    if persona is None or not vinculo.puede_vincular(persona):
        raise HTTPException(status_code=404, detail="No encontrado")
    codigo = vinculo.generar_codigo(db, persona)
    audit(db, request, "whatsapp.codigo_emitido_simulador", actor=admin, object_type="user",
          object_id=persona.id)
    request.session["wa_sim_flash"] = {
        "kind": "ok",
        "message": (f"Código para {persona.name}: {codigo} (vence en {vinculo.VIGENCIA_MIN} "
                    "minutos). Envíalo como texto desde el teléfono de prueba."),
    }
    return _volver(tel)
