"""Fase B · canal de WhatsApp (D-036). Base desechable, simulación, sin red.

Cubre: webhook (saludo, firma, idempotencia), vinculación (códigos, caducidad,
reuso, rango de prueba, freno por intentos, BAJA), reporte guiado y con IA,
emergencias, fotos, «Mis tickets», mensajes en ambos sentidos, respuestas
citando avisos, aislamiento por folio, ganchos de la web, simulador y CSP.

**Ninguna llamada de red.** Las dos funciones de `cliente.py` que podrían
salir a Meta se sustituyen por trampas que cuentan invocaciones; al final se
comprueba que en simulación nadie las tocó.
"""
import io, json, os, re, sys, tempfile, uuid, pathlib
from datetime import datetime, timedelta, timezone

TMP = tempfile.mkdtemp(prefix="aura_wa_")
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(TMP, 't.db')}"
os.environ["UPLOAD_DIR"] = os.path.join(TMP, "uploads")
os.environ["APP_ENV"] = "dev"
os.environ["DATA_MODE"] = "mock"
os.environ["TENANT_MODULE_ENABLED"] = "true"
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ["WHATSAPP_MOCK_ALLOW_AI"] = ""
# Valores explícitos: el `.env` local solo rellena lo que NO está definido,
# así que fijarlos aquí impide que una configuración de la máquina se cuele.
SECRETO = "secreto-de-prueba"
os.environ["WHATSAPP_APP_SECRET"] = SECRETO
os.environ["WHATSAPP_VERIFY_TOKEN"] = "token-de-saludo"
os.environ["WHATSAPP_PHONE_NUMBER_ID"] = ""
os.environ["WHATSAPP_TOKEN"] = ""
os.environ["WHATSAPP_DISPLAY_NUMBER"] = ""
os.environ["PUBLIC_BASE_URL"] = ""
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient
from PIL import Image
from app.main import app
from app.db import SessionLocal
from app.auth import hash_password
from app import ai_agent
from app.models import (Account, AiUsage, Lease, LeaseStatusEnum, MaintenanceTicket, Message,
                        Property, RoleEnum, TicketEvent, TicketPhoto, TicketStatusEnum, User,
                        WhatsAppConversation, WhatsAppLink, WhatsAppLinkCode, WhatsAppMessage)
from app.whatsapp import bot, cliente, vinculo

ok = fail = 0
def check(n, c, e=""):
    global ok, fail
    if c: ok += 1; print(f"  PASS  {n}")
    else: fail += 1; print(f"  FAIL  {n} {e}")

# --- Trampas de red ---------------------------------------------------------
LLAMADAS_RED = {"enviar": 0, "descargar": 0}
def _trampa_envio(payload):
    LLAMADAS_RED["enviar"] += 1
    raise AssertionError("transporte real invocado en simulación")
def _trampa_descarga(media_id, max_bytes):
    LLAMADAS_RED["descargar"] += 1
    raise AssertionError("descarga real invocada en simulación")
cliente._transporte_live = _trampa_envio
cliente._descarga_live = _trampa_descarga

# --- Utilidades -------------------------------------------------------------
def tok(cl, url):
    r = cl.get(url)
    m = re.search(r'name="csrf_token" value="([^"]+)"', r.text)
    return m.group(1) if m else None

import pyotp as _pyotp
def login(cl, email, pw="Pass123456!"):
    rr = cl.get("/login")
    t = re.search(r'name="csrf_token" value="([^"]+)"', rr.text).group(1)
    r = cl.post("/login", data={"email": email, "password": pw, "csrf_token": t},
                follow_redirects=False)
    if r.headers.get("location") == "/2fa":
        r2 = cl.get("/2fa")
        m = re.search(r'<code>([A-Z2-7]{16,})</code>', r2.text)
        if m:
            secret = m.group(1)
        else:
            d = SessionLocal(); secret = d.query(User).filter(User.email == email).first().totp_secret; d.close()
        t = re.search(r'name="csrf_token" value="([^"]+)"', r2.text).group(1)
        r = cl.post("/2fa", data={"code": _pyotp.TOTP(secret).now(), "csrf_token": t},
                    follow_redirects=False)
    return r

def jpeg_con_gps(w=2400, h=1800):
    img = Image.new("RGB", (w, h), (120, 90, 60))
    buf = io.BytesIO()
    exif = Image.Exif()
    exif[0x8825] = {1: "N", 2: (21.0, 9.0, 0.0), 3: "W", 4: (86.0, 51.0, 0.0)}
    img.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()

def tel(n):
    """Teléfono de prueba en formato de Meta (sin +)."""
    return f"52555010{n:05d}"

def e164(n):
    return "+" + tel(n)

def mensaje(frm, texto=None, boton=None, imagen=None, tipo=None, contexto=None, wa_id=None):
    msg = {"from": frm, "id": wa_id or f"wamid.test.{uuid.uuid4().hex}", "timestamp": "1700000000"}
    if boton:
        msg.update(type="interactive", interactive={"type": "button_reply",
                                                    "button_reply": {"id": boton, "title": boton}})
    elif imagen:
        msg.update(type="image", image={"id": imagen, "mime_type": "image/jpeg",
                                        "caption": texto or ""})
    elif tipo:
        msg.update(type=tipo, **{tipo: {"id": "x"}})
    else:
        msg.update(type="text", text={"body": texto or ""})
    if contexto:
        msg["context"] = {"from": "5255501000000", "id": contexto}
    return msg

def cuerpo_de(*msgs, statuses=None):
    value = {"messaging_product": "whatsapp"}
    if msgs: value["messages"] = list(msgs)
    if statuses: value["statuses"] = statuses
    return json.dumps({"object": "whatsapp_business_account",
                       "entry": [{"id": "1", "changes": [{"field": "messages", "value": value}]}]}).encode()

def post_webhook(cl, cuerpo, firma=True, secreto=SECRETO):
    headers = {"content-type": "application/json"}
    if firma:
        headers["x-hub-signature-256"] = cliente.firmar(cuerpo, secreto)
    return cl.post("/webhooks/whatsapp", content=cuerpo, headers=headers)

def ultimo_id():
    d = SessionLocal(); r = d.query(WhatsAppMessage.id).order_by(WhatsAppMessage.id.desc()).first(); d.close()
    return r[0] if r else 0

def salientes(phone_e164, desde=0):
    d = SessionLocal()
    rows = (d.query(WhatsAppMessage).filter(WhatsAppMessage.phone_e164 == phone_e164,
                                            WhatsAppMessage.direction == "out",
                                            WhatsAppMessage.id > desde)
            .order_by(WhatsAppMessage.id).all())
    d.expunge_all(); d.close()
    return rows

def escribir(cl, n, texto=None, **kw):
    """Envía como el teléfono n y devuelve los salientes que provocó (a cualquiera)."""
    antes = ultimo_id()
    r = post_webhook(cl, cuerpo_de(mensaje(tel(n), texto, **kw)))
    assert r.status_code == 200, r.status_code
    d = SessionLocal()
    rows = (d.query(WhatsAppMessage).filter(WhatsAppMessage.direction == "out",
                                            WhatsAppMessage.id > antes)
            .order_by(WhatsAppMessage.id).all())
    d.expunge_all(); d.close()
    return rows

def a(rows, phone):
    return [r for r in rows if r.phone_e164 == phone]

def texto_de(rows):
    return "\n".join((r.body or "") for r in rows)

def vincular(cl, user_id, n):
    d = SessionLocal(); u = d.get(User, user_id); codigo = vinculo.generar_codigo(d, u); d.close()
    return escribir(cl, n, f"Hola {codigo}")


with TestClient(app) as c:
    db = SessionLocal()
    adm = db.query(User).filter(User.role == RoleEnum.admin).first()
    adm.email = "adm@example.com"; adm.password_hash = hash_password("Pass123456!")
    db.commit()
    # Cuenta A sin agente (standard) y cuenta B con agente (standard_plus).
    ca = Account(name="Cuenta A", plan="standard", status="activa")
    cb = Account(name="Cuenta B", plan="standard_plus", status="activa")
    db.add_all([ca, cb]); db.commit()
    def mk(n, e, r, acc):
        u = User(name=n, email=e, password_hash=hash_password("Pass123456!"), role=r,
                 account_id=acc.id)
        db.add(u); db.commit(); db.refresh(u); return u
    oa = mk("Olga Dueña", "oa@example.com", RoleEnum.owner, ca)
    ob = mk("Omar Dueño", "ob@example.com", RoleEnum.owner, cb)
    ta = mk("Tania Inquilina", "ta@example.com", RoleEnum.tenant, ca)
    tb = mk("Tomás Inquilino", "tb@example.com", RoleEnum.tenant, cb)
    tc = mk("Toño Baja", "tc@example.com", RoleEnum.tenant, ca)
    td = mk("Tere Sin Casa", "td@example.com", RoleEnum.tenant, ca)
    pa = Property(owner_id=oa.id, account_id=ca.id, title="Casa Palmas")
    pb = Property(owner_id=ob.id, account_id=cb.id, title="Casa Brisas")
    db.add_all([pa, pb]); db.commit()
    la = Lease(property_id=pa.id, tenant_id=ta.id, status=LeaseStatusEnum.active)
    lb = Lease(property_id=pb.id, tenant_id=tb.id, status=LeaseStatusEnum.active)
    lc = Lease(property_id=pa.id, tenant_id=tc.id, status=LeaseStatusEnum.active)
    db.add_all([la, lb, lc]); db.commit()
    OA, OB, TA, TB, TC, TD = oa.id, ob.id, ta.id, tb.id, tc.id, td.id
    PA, PB, LA = pa.id, pb.id, la.id
    ADM = adm.id
    db.close()

    # Teléfonos: 1 OA, 2 OB, 3 TA, 4 TB, 5 TC, 6 TD, 9 desconocido.
    print("== 1. Saludo del webhook (GET) ==")
    r = c.get("/webhooks/whatsapp", params={"hub.mode": "subscribe",
              "hub.verify_token": "token-de-saludo", "hub.challenge": "12345"})
    check("token correcto -> devuelve el reto", r.status_code == 200 and r.text == "12345",
          f"({r.status_code} {r.text[:40]})")
    r = c.get("/webhooks/whatsapp", params={"hub.mode": "subscribe",
              "hub.verify_token": "otro", "hub.challenge": "12345"})
    check("token incorrecto -> 403", r.status_code == 403, f"({r.status_code})")
    os.environ["WHATSAPP_VERIFY_TOKEN"] = ""
    r = c.get("/webhooks/whatsapp", params={"hub.mode": "subscribe",
              "hub.verify_token": "", "hub.challenge": "12345"})
    check("sin token configurado no saluda a nadie", r.status_code == 403, f"({r.status_code})")
    os.environ["WHATSAPP_VERIFY_TOKEN"] = "token-de-saludo"

    print("\n== 2. Firma del webhook ==")
    antes = ultimo_id()
    cuerpo = cuerpo_de(mensaje(tel(9), "hola"))
    r = post_webhook(c, cuerpo, secreto="secreto-falso")
    check("firma incorrecta -> 401", r.status_code == 401, f"({r.status_code})")
    r = post_webhook(c, cuerpo, firma=False)
    check("sin firma (con secreto configurado) -> 401", r.status_code == 401, f"({r.status_code})")
    check("nada procesado con firma mala", ultimo_id() == antes)
    check("webhook exento de CSRF pero no de firma",
          post_webhook(c, cuerpo).status_code == 200)
    r = c.post("/webhooks/whatsapp", content=b"{no es json",
               headers={"x-hub-signature-256": cliente.firmar(b"{no es json", SECRETO)})
    check("JSON roto -> 400", r.status_code == 400, f"({r.status_code})")
    os.environ["DATA_MODE"] = "live"; os.environ["WHATSAPP_APP_SECRET"] = ""
    r = post_webhook(c, cuerpo_de(mensaje(tel(9), "hola")), firma=False)
    check("modo real sin secreto: rechaza todo -> 403", r.status_code == 403, f"({r.status_code})")
    os.environ["DATA_MODE"] = "mock"; os.environ["WHATSAPP_APP_SECRET"] = SECRETO

    print("\n== 3. Número desconocido ==")
    rows = escribir(c, 9, "Hola, soy el inquilino de la casa 4")
    generico = texto_de(a(rows, e164(9)))
    check("responde algo", bool(generico))
    check("respuesta genérica (pide vincular)", "vincula tu teléfono" in generico)
    check("no revela cuentas ni nombres", "Olga" not in generico and "Casa" not in generico)

    print("\n== 4. Idempotencia ==")
    wid = f"wamid.dup.{uuid.uuid4().hex}"
    antes = ultimo_id()
    post_webhook(c, cuerpo_de(mensaje(tel(9), "uno", wa_id=wid)))
    medio = ultimo_id()
    post_webhook(c, cuerpo_de(mensaje(tel(9), "uno", wa_id=wid)))
    d = SessionLocal()
    n_in = d.query(WhatsAppMessage).filter(WhatsAppMessage.wa_message_id == wid).count()
    d.close()
    check("una sola fila entrante para el mismo id", n_in == 1, f"({n_in})")
    check("el reintento no genera respuestas", ultimo_id() == medio, f"({medio} -> {ultimo_id()})")

    print("\n== 5. Vinculación desde el perfil (inquilino A) ==")
    cta = TestClient(app); login(cta, "ta@example.com")
    r = cta.get("/inquilino/perfil")
    check("perfil muestra el bloque de WhatsApp", "Vincular WhatsApp" in r.text)
    check("avisa que el canal no está activo", "todavía no está activo" in r.text)
    os.environ["WHATSAPP_DISPLAY_NUMBER"] = "+52 555 0100 0000"
    t = tok(cta, "/inquilino/perfil")
    r = cta.post("/inquilino/whatsapp/vincular", data={"csrf_token": t})
    m = re.search(r"AURA-\d{6}", r.text)
    check("se emite un código AURA-NNNNNN", bool(m))
    CODIGO_TA = m.group(0) if m else ""
    check("en simulación no hay enlace wa.me aunque haya número", "wa.me" not in r.text)
    os.environ["WHATSAPP_DISPLAY_NUMBER"] = ""
    d = SessionLocal()
    filas = d.query(WhatsAppLinkCode).filter(WhatsAppLinkCode.user_id == TA).all()
    check("el código se guarda con hash, nunca en claro",
          filas and all(CODIGO_TA[5:] not in f.code_hash and len(f.code_hash) == 64 for f in filas))
    d.close()
    rows = escribir(c, 3, f"Hola {CODIGO_TA}")
    d = SessionLocal()
    v = d.query(WhatsAppLink).filter(WhatsAppLink.user_id == TA, WhatsAppLink.revoked_at.is_(None)).first()
    check("vínculo creado con el teléfono que escribió", v and v.phone_e164 == e164(3),
          f"({v.phone_e164 if v else None})")
    d.close()
    check("responde con confirmación y menú", "quedó vinculado" in texto_de(a(rows, e164(3)))
          and "Reportar problema" in (a(rows, e164(3))[-1].meta or ""))
    rows = escribir(c, 9, CODIGO_TA)
    check("código ya usado -> no vale desde otro teléfono", "no es válido" in texto_de(rows))
    d = SessionLocal()
    check("el otro teléfono no quedó vinculado",
          d.query(WhatsAppLink).filter(WhatsAppLink.phone_e164 == e164(9)).count() == 0)
    d.close()

    print("\n== 6. Código caducado, teléfono real y teléfono ocupado ==")
    d = SessionLocal(); codigo = vinculo.generar_codigo(d, d.get(User, TB))
    fila = d.query(WhatsAppLinkCode).filter(WhatsAppLinkCode.user_id == TB,
                                            WhatsAppLinkCode.used_at.is_(None)).first()
    fila.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)
    d.commit(); d.close()
    rows = escribir(c, 4, codigo)
    check("código caducado -> rechazado", "no es válido o ya caducó" in texto_de(rows))
    d = SessionLocal(); codigo = vinculo.generar_codigo(d, d.get(User, TB)); d.close()
    antes = ultimo_id()
    # Fuera del rango reservado, pero de ficción (Ofcom +44 7700 900xxx): no es
    # una línea real de nadie (N3 de QA).
    post_webhook(c, cuerpo_de(mensaje("447700900123", codigo)))
    d = SessionLocal()
    check("teléfono fuera del rango de prueba no se vincula en simulación",
          d.query(WhatsAppLink).filter(WhatsAppLink.user_id == TB).count() == 0)
    out = d.query(WhatsAppMessage).filter(WhatsAppMessage.id > antes,
                                          WhatsAppMessage.direction == "out").all()
    check("y se le explica el rango de prueba", any("+52 555 01XX" in (o.body or "") for o in out))
    d.close()
    rows = escribir(c, 3, codigo)  # teléfono de TA intentando vincularse a TB
    check("teléfono ya vinculado a otra persona -> se rechaza", "vinculado a otra persona" in texto_de(rows))
    d = SessionLocal()
    v = d.query(WhatsAppLink).filter(WhatsAppLink.phone_e164 == e164(3),
                                     WhatsAppLink.revoked_at.is_(None)).first()
    check("no se reasigna en silencio", v and v.user_id == TA)
    d.close()
    rows = vincular(c, TB, 4)
    check("inquilino B vinculado", "quedó vinculado" in texto_de(rows))
    for uid, n in ((OA, 1), (OB, 2), (TC, 5), (TD, 6)):
        vincular(c, uid, n)
    d = SessionLocal()
    check("seis vínculos activos", d.query(WhatsAppLink).filter(WhatsAppLink.revoked_at.is_(None)).count() == 6)
    d.close()

    print("\n== 7. Freno de intentos ==")
    for i in range(5):
        escribir(c, 8, f"AURA-{i:06d}")
    d = SessionLocal(); u = d.get(User, TD); codigo_bueno = vinculo.generar_codigo(d, u); d.close()
    rows = escribir(c, 8, codigo_bueno)
    check("tras 5 fallos, ni un código válido entra", "demasiados intentos" in texto_de(rows).lower())
    d = SessionLocal()
    check("el teléfono bloqueado no quedó vinculado",
          d.query(WhatsAppLink).filter(WhatsAppLink.phone_e164 == e164(8)).count() == 0)
    d.close()

    print("\n== 8. Inquilino del plan sin agente: reporte guiado ==")
    # Llave de IA presente, pero el plan de la cuenta A no incluye el agente:
    # el asistente no debe ni intentarse.
    os.environ["ANTHROPIC_API_KEY"] = "sk-prueba"
    LLAMADAS_IA = {"n": 0}
    def _ia_prohibida(*a, **k):
        LLAMADAS_IA["n"] += 1
        raise AssertionError("IA invocada en un plan sin agente")
    ai_agent.draft_ticket = _ia_prohibida
    rows = escribir(c, 3, "hola")
    check("menú del inquilino con tres botones",
          len(json.loads(a(rows, e164(3))[-1].meta)["botones"]) == 3)
    rows = escribir(c, 3, boton="t_reportar")
    check("pregunta qué pasa", "qué pasa" in texto_de(rows))
    rows = escribir(c, 3, "Gotea la llave del lavabo desde ayer")
    check("pregunta dónde", "parte de la casa" in texto_de(rows))
    rows = escribir(c, 3, "Baño principal")
    check("pide fotos", "LISTO" in texto_de(rows))
    media = cliente.registrar_media_simulada(jpeg_con_gps(), "image/jpeg")
    rows = escribir(c, 3, imagen=media)
    check("foto recibida", "Foto recibida (1/" in texto_de(rows))
    espera = os.path.join(os.environ["UPLOAD_DIR"], "whatsapp-pendientes")
    check("la foto en espera ya está re-codificada (sin GPS en disco)",
          all(not (Image.open(os.path.join(espera, f)).getexif() or {}).get(0x8825)
              for f in os.listdir(espera)))
    rows = escribir(c, 3, "LISTO")
    resumen = a(rows, e164(3))[-1]
    check("muestra resumen con Crear/Cancelar",
          "voy a enviar" in (resumen.body or "") and "r_crear" in (resumen.meta or ""))
    rows = escribir(c, 3, boton="r_crear")
    d = SessionLocal()
    tk = d.query(MaintenanceTicket).order_by(MaintenanceTicket.id.desc()).first()
    check("ticket creado por WhatsApp", tk and tk.created_via.value == "whatsapp")
    check("en la casa del arrendamiento activo", tk.property_id == PA and tk.lease_id == LA)
    check("reportado por el inquilino vinculado", tk.reported_by_user_id == TA)
    check("ubicación y categoría sugerida", tk.location_in_unit == "Baño principal"
          and tk.category.value == "plomeria", f"({tk.location_in_unit}, {tk.category})")
    check("prioridad media (no es emergencia)", tk.priority.value == "media")
    ph = d.query(TicketPhoto).filter(TicketPhoto.ticket_id == tk.id).first()
    check("foto guardada en el ticket", ph is not None)
    from app.uploads import resolve_stored_path
    with Image.open(resolve_stored_path(ph.stored_path)) as im:
        gps = (im.getexif() or {}).get(0x8825); w, h = im.size
    check("foto re-codificada: sin GPS y <=1568 px", not gps and max(w, h) <= 1568, f"({w}x{h})")
    check("historial dice que vino por WhatsApp",
          d.query(TicketEvent).filter(TicketEvent.ticket_id == tk.id,
                                      TicketEvent.body.like("%WhatsApp%")).count() == 1)
    TK_A, REF_A = tk.id, tk.public_ref
    d.close()
    check("confirma con el folio", REF_A in texto_de(a(rows, e164(3))))
    aviso = [r for r in a(rows, e164(1)) if r.kind == "aviso_ticket"]
    check("propietario A avisado al instante", len(aviso) == 1)
    check("aviso como plantilla de utilidad ligada al ticket",
          aviso and "aura_ticket_nuevo" in aviso[0].meta and aviso[0].object_type == "ticket"
          and aviso[0].object_id == TK_A)
    AVISO_TK_A = aviso[0].wa_message_id if aviso else None
    check("propietario B NO recibe nada", not a(rows, e164(2)))
    check("las fotos en espera se limpian", os.listdir(espera) == [])
    check("el asistente nunca se invocó en el plan sin agente", LLAMADAS_IA["n"] == 0)
    os.environ.pop("ANTHROPIC_API_KEY", None)

    print("\n== 9. Emergencia ==")
    rows = escribir(c, 3, "Huele mucho a gas en la cocina")
    d = SessionLocal()
    tk = d.query(MaintenanceTicket).order_by(MaintenanceTicket.id.desc()).first()
    check("emergencia: ticket creado de inmediato", tk.id != TK_A and tk.priority.value == "emergencia")
    TK_EM = tk.id
    d.close()
    check("pasos de seguridad al inquilino", "911" in texto_de(a(rows, e164(3)))
          and "llave del gas" in texto_de(a(rows, e164(3))))
    em = [r for r in a(rows, e164(1)) if r.kind == "aviso_emergencia"]
    check("aviso de EMERGENCIA inmediato al propietario",
          len(em) == 1 and "EMERGENCIA" in em[0].body and "aura_emergencia" in em[0].meta)
    check("el aviso de emergencia no repite la descripción",
          em and em[0].body.count("Huele mucho a gas en la cocina") == 1, f"({em[0].body if em else ''})")
    from app.notificaciones import _detalle_emergencia
    check("título distinto de la descripción se conserva",
          _detalle_emergencia("Fuga de gas", "Huele en la cocina") == "Fuga de gas: Huele en la cocina")
    check("título recortado con … no se duplica",
          _detalle_emergencia("Huele a gas en…", "Huele a gas en la cocina y el patio")
          == "Huele a gas en la cocina y el patio")
    pasos =[r for r in a(rows, e164(3)) if "911" in (r.body or "")]
    check("L1: los pasos de seguridad salen ANTES del aviso al propietario",
          pasos and em and pasos[0].id < em[0].id)
    rows = escribir(c, 3, imagen=cliente.registrar_media_simulada(jpeg_con_gps(800, 600)))
    d = SessionLocal()
    check("foto posterior se añade al ticket de emergencia",
          d.query(TicketPhoto).filter(TicketPhoto.ticket_id == TK_EM).count() == 1)
    d.close()
    rows = escribir(c, 3, "LISTO")
    d = SessionLocal()
    conv = d.query(WhatsAppConversation).filter(WhatsAppConversation.phone_e164 == e164(3)).first()
    check("LISTO cierra y vuelve al menú", conv.state == "menu")
    d.close()

    d = SessionLocal(); n_tk = d.query(MaintenanceTicket).count(); d.close()
    rows = escribir(c, 3, "¿Y el gasto de mantenimiento de este mes?")
    d = SessionLocal()
    check("«gasto» en el menú no dispara una emergencia",
          d.query(MaintenanceTicket).count() == n_tk and "¿En qué te ayudo?" in texto_de(rows))
    d.close()

    print("\n== 10. Plan con agente: IA con borrador simulado ==")
    os.environ["ANTHROPIC_API_KEY"] = "sk-prueba"; os.environ["WHATSAPP_MOCK_ALLOW_AI"] = "1"
    turnos = {"n": 0}
    def _ia_falsa(conversation, images=None, db=None):
        turnos["n"] += 1
        uso = {"input_tokens": 100, "output_tokens": 50, "cost_usd": 0.0004,
               "model": "claude-haiku-4-5", "image_count": len(images or [])}
        if turnos["n"] == 1:
            return {"ready": False, "follow_up_question": "¿Desde cuándo pasa?", "title": "",
                    "description": "", "category": "otro", "priority": "media",
                    "is_emergency": False, "confidence": 0.3, "_usage": uso}
        return {"ready": True, "title": "Refrigerador no enfría", "follow_up_question": "",
                "description": "El refrigerador dejó de enfriar hace dos días.",
                "category": "electrodomestico", "priority": "alta",
                "location_in_unit": "Cocina", "is_emergency": False, "confidence": 0.9,
                "_usage": uso}
    ai_agent.draft_ticket = _ia_falsa
    d = SessionLocal(); usos_antes = d.query(AiUsage).count(); d.close()
    escribir(c, 4, boton="t_reportar")
    rows = escribir(c, 4, "El refri no enfría")
    check("el asistente pregunta", "¿Desde cuándo pasa?" in texto_de(rows))
    rows = escribir(c, 4, "Desde el lunes")
    check("resumen con el borrador del asistente", "Refrigerador no enfría" in texto_de(rows))
    rows = escribir(c, 4, boton="r_crear")
    d = SessionLocal()
    tk = d.query(MaintenanceTicket).order_by(MaintenanceTicket.id.desc()).first()
    check("ticket con datos del asistente", tk.title == "Refrigerador no enfría"
          and tk.category.value == "electrodomestico" and float(tk.ai_confidence) == 0.9)
    check("en la casa de B, vía WhatsApp", tk.property_id == PB and tk.created_via.value == "whatsapp")
    check("consumo de IA registrado (tope mensual)", d.query(AiUsage).count() == usos_antes + 2)
    TK_B, REF_B = tk.id, tk.public_ref
    d.close()
    check("propietario B avisado", any(r.kind == "aviso_ticket" for r in a(rows, e164(2))))

    print("\n== 11. IA caída -> se cae al flujo guiado ==")
    def _ia_caida(*a_, **k):
        raise ai_agent.AgentUnavailable("sin servicio")
    ai_agent.draft_ticket = _ia_caida
    escribir(c, 4, boton="t_reportar")
    rows = escribir(c, 4, "Se atoró la puerta del clóset")
    tx = texto_de(rows)
    check("avisa y sigue paso a paso sin perder lo dicho",
          "no está disponible" in tx and "parte de la casa" in tx)
    escribir(c, 4, "Recámara")
    escribir(c, 4, "listo")
    rows = escribir(c, 4, boton="r_crear")
    d = SessionLocal()
    tk = d.query(MaintenanceTicket).order_by(MaintenanceTicket.id.desc()).first()
    check("ticket creado por la vía guiada", "clóset" in tk.title and tk.ai_confidence is None)
    d.close()
    os.environ.pop("ANTHROPIC_API_KEY", None); os.environ.pop("WHATSAPP_MOCK_ALLOW_AI", None)
    ai_agent.draft_ticket = _ia_prohibida

    print("\n== 12. Mis tickets ==")
    rows = escribir(c, 3, boton="t_tickets")
    tx = texto_de(rows)
    check("lista los propios", REF_A in tx)
    check("no lista los de otro inquilino", REF_B not in tx)

    print("\n== 13. Inquilino -> propietario ==")
    escribir(c, 3, boton="t_mensaje")
    rows = escribir(c, 3, "¿Puedo pintar la recámara?")
    d = SessionLocal()
    m = d.query(Message).filter(Message.body == "¿Puedo pintar la recámara?").first()
    check("se guarda como Message", m is not None)
    check("dirigido a su propietario (resuelto en servidor)", m and m.sender_user_id == TA
          and m.recipient_user_id == OA)
    MSG_TA = m.id
    d.close()
    av = [r for r in a(rows, e164(1)) if r.kind == "aviso_mensaje"]
    check("propietario avisado con plantilla ligada al mensaje",
          len(av) == 1 and av[0].object_type == "message" and av[0].object_id == MSG_TA)
    AVISO_MSG = av[0].wa_message_id if av else None

    print("\n== 14. Propietario responde citando ==")
    rows = escribir(c, 1, "Mañana a las 10 va el plomero", contexto=AVISO_TK_A)
    d = SessionLocal()
    ev = d.query(TicketEvent).filter(TicketEvent.ticket_id == TK_A,
                                     TicketEvent.body == "Mañana a las 10 va el plomero").first()
    check("comentario en el ticket citado", ev is not None and ev.actor_user_id == OA)
    d.close()
    check("se le confirma a qué se envió", REF_A in texto_de(a(rows, e164(1))))
    check("el inquilino recibe el comentario",
          any(r.kind == "aviso_comentario" for r in a(rows, e164(3))))
    rows = escribir(c, 1, "Sí, adelante", contexto=AVISO_MSG)
    d = SessionLocal()
    m = d.query(Message).filter(Message.body == "Sí, adelante").first()
    check("respuesta a un mensaje -> Message al inquilino", m and m.sender_user_id == OA
          and m.recipient_user_id == TA)
    d.close()
    check("y el inquilino recibe aviso", any(r.kind == "aviso_mensaje" for r in a(rows, e164(3))))

    print("\n== 15. Aislamiento por folio y por cita ==")
    rows_ajeno = escribir(c, 1, f"{REF_B} ya voy")
    rows_nada = escribir(c, 1, "TCK-2026-9999 ya voy")
    t1 = texto_de(a(rows_ajeno, e164(1))).replace(REF_B, "REF")
    t2 = texto_de(a(rows_nada, e164(1))).replace("TCK-2026-9999", "REF")
    check("folio ajeno y folio inexistente: misma respuesta", t1 == t2 and t1, f"({t1!r} vs {t2!r})")
    d = SessionLocal()
    check("no se comentó el ticket ajeno",
          d.query(TicketEvent).filter(TicketEvent.ticket_id == TK_B,
                                      TicketEvent.body == "ya voy").count() == 0)
    d.close()
    aviso_b = [r for r in salientes(e164(2)) if r.kind == "aviso_ticket"][0].wa_message_id
    rows = escribir(c, 1, "intento", contexto=aviso_b)
    d = SessionLocal()
    check("citar el aviso de otro propietario no comenta nada",
          d.query(TicketEvent).filter(TicketEvent.body == "intento").count() == 0)
    d.close()
    rows = escribir(c, 1, f"{REF_A} Ya compré la refacción")
    d = SessionLocal()
    check("folio propio + texto -> comentario",
          d.query(TicketEvent).filter(TicketEvent.ticket_id == TK_A,
                                      TicketEvent.body == "Ya compré la refacción").count() == 1)
    d.close()
    rows = escribir(c, 1, boton="o_pendientes")
    tx = texto_de(a(rows, e164(1)))
    check("Pendientes lista solo sus casas", REF_A in tx and REF_B not in tx)
    check("emergencias primero", tx.index("EMERGENCIA") < tx.index(REF_A))

    print("\n== 16. Tipos no soportados, baja y personas inactivas ==")
    rows = escribir(c, 3, tipo="audio")
    check("nota de voz -> pide texto", "solo puedo leer texto" in texto_de(rows))
    # D-037: ningún documento se recibe por WhatsApp; se dice dónde subirlo.
    # El detalle (enlace, nada en disco ni en la base): sección D-037 abajo.
    rows = escribir(c, 3, tipo="document")
    check("documento -> se sube en la plataforma, no aquí",
          "no recibo documentos" in texto_de(rows) and "Documentos" in texto_de(rows))
    d = SessionLocal(); d.get(User, TC).is_active = False; d.commit(); d.close()
    rows = escribir(c, 5, "hola")
    check("usuario dado de baja: misma respuesta que un desconocido",
          texto_de(rows) == generico, f"({texto_de(rows)[:60]!r})")
    rows = escribir(c, 6, "BAJA")
    check("BAJA confirma", "ya no está vinculado" in texto_de(rows))
    d = SessionLocal()
    v = d.query(WhatsAppLink).filter(WhatsAppLink.user_id == TD).first()
    check("el vínculo se revoca, no se borra", v is not None and v.revoked_at is not None
          and v.revoked_reason == "baja_por_whatsapp")
    d.close()
    rows = escribir(c, 6, "hola")
    check("tras BAJA, respuesta genérica", texto_de(rows) == generico)
    vincular(c, TD, 6)
    rows = escribir(c, 6, boton="t_reportar")
    check("inquilino sin arrendamiento activo: no hay casa de la que reportar",
          "No encontré un arrendamiento activo" in texto_de(rows))

    print("\n== 17. Caducidad de la conversación ==")
    escribir(c, 3, boton="t_reportar")
    escribir(c, 3, "Se fue la luz del pasillo")
    d = SessionLocal()
    conv = d.query(WhatsAppConversation).filter(WhatsAppConversation.phone_e164 == e164(3)).first()
    check("a mitad del reporte", conv.state == "r_donde")
    conv.updated_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=31)
    d.commit(); d.close()
    rows = escribir(c, 3, "hola")
    check("tras 30 min vuelve al menú y lo dice", "inactividad" in texto_de(rows))
    d = SessionLocal()
    check("estado reiniciado", d.query(WhatsAppConversation).filter(
        WhatsAppConversation.phone_e164 == e164(3)).first().state == "menu")
    d.close()

    print("\n== 18. Ganchos de la web ==")
    coa = TestClient(app); login(coa, "oa@example.com")
    antes = ultimo_id()
    t = tok(coa, f"/owner/tickets/{TK_A}")
    r = coa.post(f"/owner/tickets/{TK_A}/actualizar",
                 data={"accion": "comentar", "body": "Comentario desde la web", "csrf_token": t},
                 follow_redirects=False)
    check("comentar en la web sigue funcionando", r.status_code == 302)
    check("comentario web -> aviso al inquilino",
          any(x.kind == "aviso_comentario" and "Comentario desde la web" in (x.body or "")
              for x in salientes(e164(3), antes)))
    antes = ultimo_id()
    t = tok(coa, f"/owner/tickets/{TK_A}")
    coa.post(f"/owner/tickets/{TK_A}/actualizar",
             data={"accion": "en_proceso", "body": "", "csrf_token": t}, follow_redirects=False)
    check("cambio de estado -> aviso al inquilino",
          any(x.kind == "aviso_estado" and "En progreso" in (x.body or "")
              for x in salientes(e164(3), antes)))
    antes = ultimo_id()
    t = tok(coa, "/owner/mensajes")
    coa.post("/owner/mensajes", data={"recipient_id": TA, "subject": "", "body": "Hola Tania",
                                      "csrf_token": t}, follow_redirects=False)
    check("mensaje web del propietario -> aviso al inquilino",
          any(x.kind == "aviso_mensaje" for x in salientes(e164(3), antes)))
    antes = ultimo_id()
    t = tok(cta, "/inquilino/tickets/nuevo")
    r = cta.post("/inquilino/tickets/nuevo",
                 data={"title": "Gotea el boiler", "description": "", "category": "plomeria",
                       "priority": "media", "location_in_unit": "", "csrf_token": t},
                 follow_redirects=False)
    check("formulario web sigue creando tickets", r.status_code == 302)
    d = SessionLocal()
    tkw = d.query(MaintenanceTicket).order_by(MaintenanceTicket.id.desc()).first()
    check("el de la web sigue siendo created_via=form", tkw.created_via.value == "form")
    d.close()
    check("ticket web -> aviso al propietario",
          any(x.kind == "aviso_ticket" for x in salientes(e164(1), antes)))
    # Un fallo del aviso no puede tumbar la acción web.
    original = cliente.enviar_plantilla
    def _plantilla_rota(*a_, **k):
        raise RuntimeError("Meta caída")
    cliente.enviar_plantilla = _plantilla_rota
    t = tok(coa, f"/owner/tickets/{TK_A}")
    r = coa.post(f"/owner/tickets/{TK_A}/actualizar",
                 data={"accion": "comentar", "body": "Aunque falle el aviso", "csrf_token": t},
                 follow_redirects=False)
    cliente.enviar_plantilla = original
    d = SessionLocal()
    check("si el aviso falla, la acción web se completa igual", r.status_code == 302 and
          d.query(TicketEvent).filter(TicketEvent.body == "Aunque falle el aviso").count() == 1)
    d.close()

    print("\n== 19. Perfil: desvincular y CSP ==")
    r = coa.get("/owner/perfil")
    check("perfil del propietario muestra su vínculo", e164(1) in r.text and "Desvincular" in r.text)
    for url, cl in (("/owner/perfil", coa), ("/inquilino/perfil", cta)):
        body = cl.get(url).text
        check(f"{url} sin código en línea",
              'style="' not in body and "onclick=" not in body and "<script>" not in body)
    t = tok(coa, "/owner/perfil")
    r = coa.post("/owner/whatsapp/desvincular", data={"csrf_token": t})
    d = SessionLocal()
    v = d.query(WhatsAppLink).filter(WhatsAppLink.user_id == OA).order_by(WhatsAppLink.id.desc()).first()
    check("desvincular desde el perfil revoca", v.revoked_at is not None and v.revoked_reason == "perfil")
    d.close()
    antes = ultimo_id()
    t = tok(cta, "/inquilino/mensajes")
    cta.post("/inquilino/mensajes", data={"subject": "", "body": "¿Sigue en pie?", "csrf_token": t},
             follow_redirects=False)
    check("sin vínculo no se envía aviso", not salientes(e164(1), antes))
    vincular(c, OA, 1)

    print("\n== 20. Simulador del administrador ==")
    anon = TestClient(app)
    check("anónimo -> 404", anon.get("/admin/whatsapp/simulador").status_code == 404)
    check("inquilino -> 404", cta.get("/admin/whatsapp/simulador").status_code == 404)
    check("propietario -> 404", coa.get("/admin/whatsapp/simulador").status_code == 404)
    cad = TestClient(app); login(cad, "adm@example.com")
    r = cad.get("/admin/whatsapp/simulador")
    check("admin en simulación -> 200", r.status_code == 200, f"({r.status_code})")
    check("simulador sin código en línea",
          'style="' not in r.text and "onclick=" not in r.text and "<script>" not in r.text)
    t = tok(cad, f"/admin/whatsapp/simulador?tel={e164(3)}")
    r = cad.post("/admin/whatsapp/simulador", data={"tel": e164(3), "tipo": "texto",
                 "texto": "menu", "csrf_token": t})
    check("enviar como un teléfono de prueba", r.status_code == 200 and "¿En qué te ayudo?" in r.text)
    check("la conversación muestra botones pulsables", 'name="boton_id" value="t_reportar"' in r.text)
    t = tok(cad, f"/admin/whatsapp/simulador?tel={e164(3)}")
    r = cad.post("/admin/whatsapp/simulador", data={"tel": e164(3), "tipo": "boton",
                 "boton_id": "t_tickets", "boton_titulo": "Mis tickets", "csrf_token": t})
    check("pulsar un botón en el simulador", REF_A in r.text)
    t = tok(cad, f"/admin/whatsapp/simulador?tel={e164(3)}")
    r = cad.post("/admin/whatsapp/simulador", data={"tel": e164(3), "tipo": "foto", "texto": "",
                 "csrf_token": t}, files={"foto": ("f.jpg", jpeg_con_gps(400, 300), "image/jpeg")})
    # D-037: una foto en el menú no se guarda; se ofrece empezar un reporte.
    check("subir foto en el simulador: no se guarda, ofrece reportar",
          r.status_code == 200 and "No guardé tu foto" in r.text
          and 'name="boton_id" value="t_reportar"' in r.text
          and 'value="d_guardar"' not in r.text)
    t = tok(cad, f"/admin/whatsapp/simulador?tel={e164(3)}")
    r = cad.post("/admin/whatsapp/simulador", data={"tel": e164(3), "tipo": "boton",
                 "boton_id": "t_reportar", "boton_titulo": "Reportar problema", "csrf_token": t})
    check("«Reportar problema» después de la foto arranca el reporte",
          r.status_code == 200 and "Cuéntame qué pasa" in r.text)
    t = tok(cad, f"/admin/whatsapp/simulador?tel={e164(3)}")
    cad.post("/admin/whatsapp/simulador", data={"tel": e164(3), "tipo": "texto",
             "texto": "cancelar", "csrf_token": t})
    t = tok(cad, "/admin/whatsapp/simulador")
    r = cad.post("/admin/whatsapp/simulador", data={"tel": "+44 7700 900456", "tipo": "texto",
                 "texto": "hola", "csrf_token": t})
    check("teléfono real rechazado en el simulador", "teléfono de prueba" in r.text)
    t = tok(cad, "/admin/whatsapp/simulador")
    r = cad.post("/admin/whatsapp/simulador/codigo", data={"user_id": TB, "tel": "", "csrf_token": t})
    check("generar código desde el simulador", re.search(r"AURA-\d{6}", r.text) is not None)
    os.environ["DATA_MODE"] = "live"
    r = cad.get("/admin/whatsapp/simulador")
    os.environ["DATA_MODE"] = "mock"
    check("fuera de simulación el simulador no existe -> 404", r.status_code == 404, f"({r.status_code})")

    print("\n== 21. Acuses de entrega ==")
    ultimo = salientes(e164(3))[-1]
    post_webhook(c, cuerpo_de(statuses=[{"id": ultimo.wa_message_id, "status": "delivered"}]))
    d = SessionLocal()
    check("acuse actualiza el estado del saliente",
          d.query(WhatsAppMessage).filter(WhatsAppMessage.id == ultimo.id).first().status == "delivered")
    d.close()

    print("\n== 22. Transporte: simulación nunca sale; el real solo con live + credenciales ==")
    os.environ["WHATSAPP_PHONE_NUMBER_ID"] = "123"; os.environ["WHATSAPP_TOKEN"] = "tkn"
    d = SessionLocal()
    f = cliente.enviar_texto(d, e164(3), "prueba con credenciales en simulación")
    check("con credenciales pero en simulación: solo bitácora", f.status == "simulado"
          and f.wa_message_id.startswith("sim-out-"))
    check("ninguna llamada de red en toda la simulación",
          LLAMADAS_RED == {"enviar": 0, "descargar": 0}, f"({LLAMADAS_RED})")
    os.environ["DATA_MODE"] = "live"
    enviados = []
    cliente._transporte_live = lambda payload: enviados.append(payload) or "wamid.REAL1"
    f = cliente.enviar_texto(d, e164(3), "texto real")
    check("en live con credenciales usa el transporte real", f.status == "enviado"
          and f.wa_message_id == "wamid.REAL1" and enviados and enviados[0]["to"] == tel(3))
    check("en live el cuerpo NO se guarda", f.body is None)
    def _falla(payload):
        raise RuntimeError("500")
    cliente._transporte_live = _falla
    f = cliente.enviar_texto(d, e164(3), "falla")
    check("un fallo de Meta se registra y no lanza", f.status == "error" and f.error)
    os.environ["WHATSAPP_TOKEN"] = ""
    cliente._transporte_live = _trampa_envio
    f = cliente.enviar_texto(d, e164(3), "sin credenciales")
    check("live sin credenciales: canal apagado, sin llamada", f.status == "canal_apagado"
          and LLAMADAS_RED["enviar"] == 0)
    os.environ["DATA_MODE"] = "mock"; os.environ["WHATSAPP_PHONE_NUMBER_ID"] = ""
    try:
        cliente.enviar_botones(d, e164(3), "x", [("a", "1"), ("b", "2"), ("c", "3"), ("d", "4")])
        check("más de 3 botones se rechaza", False)
    except ValueError:
        check("más de 3 botones se rechaza", True)
    d.close()

    print("\n== 23. Bitácora ==")
    d = SessionLocal()
    sin_cuerpo_live = d.query(WhatsAppMessage).filter(WhatsAppMessage.status == "enviado",
                                                      WhatsAppMessage.body.isnot(None)).count()
    check("nada enviado en live guarda cuerpo", sin_cuerpo_live == 0)
    check("los vínculos revocados siguen en la tabla",
          d.query(WhatsAppLink).filter(WhatsAppLink.revoked_at.isnot(None)).count() >= 2)
    d.close()

    print("\n== 24. Plantillas que se someten a Meta ==")
    for nombre, p in cliente.PLANTILLAS.items():
        cuerpo = p["cuerpo"].strip()
        variables = set(re.findall(r"\{\{(\d+)\}\}", cuerpo))
        check(f"{nombre}: utilidad, ni empieza ni termina en variable, ejemplo completo",
              p["categoria"] == "UTILITY" and not cuerpo.startswith("{{")
              and not cuerpo.endswith("}}") and len(variables) == len(p["ejemplo"])
              and variables == {str(i) for i in range(1, len(variables) + 1)})

    print("\n== 25. Fotos en espera abandonadas ==")
    espera = os.path.join(os.environ["UPLOAD_DIR"], "whatsapp-pendientes")
    vieja = os.path.join(espera, "abandonada.jpg")
    with open(vieja, "wb") as fh:
        fh.write(b"x")
    hace_dos_dias = datetime.now().timestamp() - 2 * 24 * 3600
    os.utime(vieja, (hace_dos_dias, hace_dos_dias))
    escribir(c, 3, boton="t_reportar")
    escribir(c, 3, imagen=cliente.registrar_media_simulada(jpeg_con_gps(300, 200)))
    check("una foto en espera de hace días se purga", not os.path.exists(vieja))
    check("la foto nueva sí queda en espera", len(os.listdir(espera)) == 1)
    escribir(c, 3, "cancelar")
    check("cancelar descarta la foto en espera", os.listdir(espera) == [])

    # ---------------- Regresiones de la revisión de QA (2026-12-03) ----------------
    def estado_de(n):
        d = SessionLocal()
        cv = d.query(WhatsAppConversation).filter(WhatsAppConversation.phone_e164 == e164(n)).first()
        st = cv.state if cv else None
        d.close(); return st

    def ultimo_ticket():
        d = SessionLocal(); x = d.query(MaintenanceTicket).order_by(MaintenanceTicket.id.desc()).first()
        d.expunge_all(); d.close(); return x

    print("\n== QA M1. Cancelar o menú tras una emergencia no la «retira» ==")
    for palabra in ("cancelar", "menú"):
        escribir(c, 3, "Sale humo del contacto de la sala")
        tk_em = ultimo_ticket()
        check(f"M1 ({palabra}): emergencia creada", tk_em.priority.value == "emergencia")
        rows = escribir(c, 3, palabra)
        tx = texto_de(a(rows, e164(3)))
        check(f"M1 ({palabra}): dice que ya se envió al propietario",
              "ya se envió a tu propietario" in tx and tk_em.public_ref in tx, f"({tx[:80]!r})")
        check(f"M1 ({palabra}): nunca dice que quedó sin enviar", "sin enviar" not in tx)
        d = SessionLocal()
        check(f"M1 ({palabra}): el ticket sigue abierto",
              d.get(MaintenanceTicket, tk_em.id).status == TicketStatusEnum.open)
        d.close()
        check(f"M1 ({palabra}): la conversación vuelve al menú", estado_de(3) == "menu")

    print("\n== QA M2. Texto libre en la confirmación ==")
    escribir(c, 3, boton="t_reportar")
    escribir(c, 3, "Se trabó la ventana")
    escribir(c, 3, "Sala")
    escribir(c, 3, "LISTO")
    rows = escribir(c, 3, "Es la ventana grande")
    check("M2: un detalle normal se añade y se vuelve a mostrar el resumen",
          "Lo añadí al reporte" in texto_de(rows) and "Es la ventana grande" in texto_de(rows)
          and estado_de(3) == "r_confirmar")
    antes_tk = ultimo_ticket().id
    rows = escribir(c, 3, "Ahora sale humo de la lavadora")
    tk = ultimo_ticket()
    check("M2: emergencia en la confirmación crea ticket de emergencia",
          tk.id != antes_tk and tk.priority.value == "emergencia")
    check("M2: el texto no se pierde", "humo de la lavadora" in (tk.description or ""))
    check("M2: pasos de seguridad al inquilino", "911" in texto_de(a(rows, e164(3))))
    check("M2: aviso de emergencia al propietario",
          any(r.kind == "aviso_emergencia" and r.object_id == tk.id for r in a(rows, e164(1))))
    escribir(c, 3, "LISTO")

    print("\n== QA M3. Módulo de inquilinos apagado ==")
    os.environ["TENANT_MODULE_ENABLED"] = "false"
    antes_tk = ultimo_ticket().id
    rows = escribir(c, 3, "Huele a gas")
    check("M3: el inquilino recibe «no disponible»", "no está disponible" in texto_de(rows))
    check("M3: no se crea ningún ticket", ultimo_ticket().id == antes_tk)
    check("M3: no se avisa a ningún propietario", not a(rows, e164(1)))
    antes = ultimo_id()
    t = tok(coa, f"/owner/tickets/{TK_A}")
    coa.post(f"/owner/tickets/{TK_A}/actualizar",
             data={"accion": "comentar", "body": "Con el módulo apagado", "csrf_token": t},
             follow_redirects=False)
    check("M3: sin avisos al inquilino", not salientes(e164(3), antes))
    rows = escribir(c, 1, boton="o_pendientes")
    check("M3: el propietario sigue funcionando", "reportes abiertos" in texto_de(rows))
    rows = escribir(c, 3, "BAJA")
    check("M3: BAJA no depende del interruptor", "ya no está vinculado" in texto_de(rows))
    os.environ["TENANT_MODULE_ENABLED"] = "true"
    vincular(c, TA, 3)

    print("\n== QA M4. Un atajo solo no es una descripción ==")
    for atajo in ("reportar", "1", "Reportar problema"):
        escribir(c, 3, "menú")
        rows = escribir(c, 3, atajo)
        check(f"M4 («{atajo}»): pregunta qué pasa, no dónde",
              "qué pasa" in texto_de(rows) and "parte de la casa" not in texto_de(rows)
              and estado_de(3) == "r_que")
        escribir(c, 3, "cancelar")
    rows = escribir(c, 3, "reportar: se cayó el zoclo")
    check("M4: atajo con contenido sí cuenta como descripción", "parte de la casa" in texto_de(rows))
    escribir(c, 3, "cancelar")

    print("\n== QA L1. Los pasos de seguridad salen aunque falle crear el ticket ==")
    import app.tickets_servicio as _ts
    _crear_original = _ts.crear_ticket
    def _crear_roto(*a_, **k):
        raise RuntimeError("base caída")
    _ts.crear_ticket = _crear_roto
    antes_tk = ultimo_ticket().id
    rows = escribir(c, 3, "Hay fuego en la cocina")
    _ts.crear_ticket = _crear_original
    tx = texto_de(a(rows, e164(3)))
    check("L1: el inquilino recibe los pasos de seguridad", "911" in tx and "sal de inmediato" in tx)
    check("L1: y luego el aviso de fallo", "algo falló" in tx)
    check("L1: no se creó ticket", ultimo_ticket().id == antes_tk)
    escribir(c, 3, "cancelar")

    print("\n== QA L3. Un código dentro de un mensaje de alguien vinculado ==")
    escribir(c, 3, boton="t_mensaje")
    antes = ultimo_id()
    rows = escribir(c, 3, "Mi código de portón es AURA-123456")
    d = SessionLocal()
    check("L3: el mensaje llega al propietario",
          d.query(Message).filter(Message.body == "Mi código de portón es AURA-123456").count() == 1)
    check("L3: no cuenta como intento fallido",
          d.query(WhatsAppMessage).filter(WhatsAppMessage.id > antes,
                                          WhatsAppMessage.status == "codigo_invalido").count() == 0)
    d.close()
    rows = escribir(c, 3, "AURA-000001")
    check("L3: el código solo, desde un teléfono vinculado, sí se evalúa",
          "no es válido" in texto_de(rows))

    print("\n== QA L4. Cabecera de firma no ASCII ==")
    cuerpo = cuerpo_de(mensaje(tel(9), "hola"))
    r = c.post("/webhooks/whatsapp", content=cuerpo,
               headers={"content-type": "application/json",
                        "x-hub-signature-256": "sha256=caf\xe9".encode("latin-1")})
    check("L4: firma con caracteres no ASCII -> 401, no 500", r.status_code == 401, f"({r.status_code})")

    print("\n== QA L5. Un elemento roto no tumba el lote ==")
    bueno1 = mensaje(tel(9), "uno de un lote")
    bueno2 = mensaje(tel(9), "dos de un lote")
    rompe = mensaje(tel(9), "este revienta")
    lote = {"object": "whatsapp_business_account", "entry": [
        "no soy un diccionario",
        {"changes": "tampoco"},
        {"changes": [{"value": {"messages": [
            "texto suelto", {"id": {"raro": 1}, "from": tel(9)}, {"id": "x", "from": 12345},
            bueno1, rompe, bueno2]}}]},
    ]}
    _pm_original = bot.procesar_mensaje
    def _pm(db_, msg):
        if isinstance(msg, dict) and msg.get("id") == rompe["id"]:
            raise RuntimeError("fallo inyectado")
        return _pm_original(db_, msg)
    bot.procesar_mensaje = _pm
    body = json.dumps(lote).encode()
    r = post_webhook(c, body)
    bot.procesar_mensaje = _pm_original
    check("L5: el webhook responde 200", r.status_code == 200)
    d = SessionLocal()
    vistos = {w for (w,) in d.query(WhatsAppMessage.wa_message_id).filter(
        WhatsAppMessage.wa_message_id.in_([bueno1["id"], bueno2["id"]])).all()}
    d.close()
    check("L5: los mensajes válidos del lote se procesan, antes y después del que falla",
          vistos == {bueno1["id"], bueno2["id"]}, f"({len(vistos)})")
    from app.routers import whatsapp as _rw
    _pp = bot.procesar_payload
    bot.procesar_payload = lambda db_, p: (_ for _ in ()).throw(RuntimeError("todo mal"))
    try:
        _rw._procesar_en_segundo_plano({"entry": []})
        check("L5: la tarea en segundo plano nunca deja escapar una excepción", True)
    except Exception:
        check("L5: la tarea en segundo plano nunca deja escapar una excepción", False)
    bot.procesar_payload = _pp

    print("\n== QA L7. Un solo criterio de arrendamiento ==")
    d = SessionLocal()
    te = User(name="Tadeo Dos Casas", email="te@example.com", account_id=None,
              password_hash=hash_password("Pass123456!"), role=RoleEnum.tenant)
    d.add(te); d.commit()
    d.add(Lease(property_id=PA, tenant_id=te.id, status=LeaseStatusEnum.active)); d.commit()
    d.add(Lease(property_id=PB, tenant_id=te.id, status=LeaseStatusEnum.active)); d.commit()
    TE = te.id
    from app.scoping import active_lease_of
    check("L7: el helper elige el arrendamiento activo más reciente",
          active_lease_of(d, te).property_id == PB)
    # Mensaje a OA sin casa: el aviso NO puede nombrar la casa de OB.
    m = Message(sender_user_id=TE, recipient_user_id=OA, body="Hola, soy Tadeo")
    d.add(m); d.commit()
    from app import notificaciones
    antes = ultimo_id()
    notificaciones.notificar_mensaje(d, m)
    d.close()
    tx = texto_de(salientes(e164(1), antes))
    check("L7: el aviso nunca nombra una casa de otra cuenta",
          "Casa Brisas" not in tx and "Hola, soy Tadeo" in tx, f"({tx[:90]!r})")
    vincular(c, TE, 7)
    escribir(c, 7, boton="t_mensaje")
    rows = escribir(c, 7, "Mensaje por WhatsApp")
    d = SessionLocal()
    mm = d.query(Message).filter(Message.body == "Mensaje por WhatsApp").first()
    check("L7: el bot usa el mismo arrendamiento (el más reciente)", mm and mm.recipient_user_id == OB)
    d.close()
    check("L7: y el aviso nombra esa misma casa",
          "Casa Brisas" in texto_de(a(rows, e164(2))))

    print("\n== QA I1. Sin IA en simulación salvo opt-in ==")
    os.environ["ANTHROPIC_API_KEY"] = "sk-prueba"
    os.environ.pop("WHATSAPP_MOCK_ALLOW_AI", None)
    LLAMADAS_IA["n"] = 0
    ai_agent.draft_ticket = _ia_prohibida
    escribir(c, 4, "cancelar")
    rows = escribir(c, 4, boton="t_reportar")
    check("I1: plan «+» con llave pero sin opt-in usa el flujo guiado",
          "qué pasa" in texto_de(rows) and estado_de(4) == "r_que")
    escribir(c, 4, "La regadera no calienta")
    check("I1: nunca se llamó a Anthropic", LLAMADAS_IA["n"] == 0)
    escribir(c, 4, "cancelar")
    from app.whatsapp.bot import ia_permitida_en_modo
    os.environ["WHATSAPP_MOCK_ALLOW_AI"] = "1"
    check("I1: con WHATSAPP_MOCK_ALLOW_AI=1 se permite a propósito", ia_permitida_en_modo())
    os.environ["WHATSAPP_MOCK_ALLOW_AI"] = "true"
    check("I1: solo el valor exacto 1 lo enciende", not ia_permitida_en_modo())
    os.environ.pop("WHATSAPP_MOCK_ALLOW_AI", None); os.environ.pop("ANTHROPIC_API_KEY", None)

    # ---------------- D-037: solo fotos de tickets, y aviso de privacidad ----------------
    print("\n== D-037 a. Un documento por WhatsApp: enlace, y nada en disco ni en la base ==")
    from app.models import SharedDocument
    from app.whatsapp.bot import T_AVISO_PRIVACIDAD
    DESCARGAS = {"n": 0}
    _descargar_real = cliente.descargar_media
    def _descarga_espia(*a_, **k):
        DESCARGAS["n"] += 1
        return _descargar_real(*a_, **k)
    cliente.descargar_media = _descarga_espia
    espera = os.path.join(os.environ["UPLOAD_DIR"], "whatsapp-pendientes")
    def archivos_en_disco():
        raiz = os.environ["UPLOAD_DIR"]
        return sorted(os.path.relpath(os.path.join(r, f), raiz)
                      for r, _ds, fs in os.walk(raiz) for f in fs)
    def n_shared():
        d = SessionLocal(); n = d.query(SharedDocument).count(); d.close(); return n
    def doc_msg(frm, mime="application/pdf", nombre="contrato.pdf"):
        media = cliente.registrar_media_simulada(b"%PDF-1.4\n%prueba\n%%EOF\n", mime)
        return {"from": frm, "id": f"wamid.d037.{uuid.uuid4().hex}", "timestamp": "1700000000",
                "type": "document", "document": {"id": media, "mime_type": mime,
                                                  "filename": nombre, "caption": ""}}
    def escribir_msg(msg):
        antes = ultimo_id()
        assert post_webhook(c, cuerpo_de(msg)).status_code == 200
        return salientes("+" + msg["from"], antes)
    escribir(c, 3, "cancelar")
    os.environ["PUBLIC_BASE_URL"] = ""
    disco_antes, docs_antes = archivos_en_disco(), n_shared()
    rows = escribir_msg(doc_msg(tel(3)))
    tx = texto_de(rows)
    check("D-037: PDF del inquilino -> dice que se sube en la plataforma",
          "no recibo documentos" in tx and "no guardé el archivo" in tx, f"({tx[:120]!r})")
    check("D-037: sin URL pública, la ruta en palabras",
          "entra a la plataforma → Documentos" in tx)
    check("D-037: el archivo ni se descarga", DESCARGAS["n"] == 0)
    check("D-037: nada nuevo en disco", archivos_en_disco() == disco_antes)
    check("D-037: nada en la base (ni expediente ni espera)",
          n_shared() == docs_antes and estado_de(3) == "menu")
    d = SessionLocal()
    entrada = (d.query(WhatsAppMessage).filter(WhatsAppMessage.direction == "in",
               WhatsAppMessage.phone_e164 == e164(3)).order_by(WhatsAppMessage.id.desc()).first())
    check("D-037: la bitácora lo marca como rechazado, sin nombre de archivo",
          entrada.status == "documento_rechazado" and "contrato.pdf" not in (entrada.body or "")
          and "contrato.pdf" not in (entrada.meta or ""))
    d.close()
    check("D-037: y ofrece el menú", "t_reportar" in (rows[-1].meta or ""))
    os.environ["PUBLIC_BASE_URL"] = "https://plataforma.example.com/"
    rows = escribir_msg(doc_msg(tel(3), "application/msword", "contrato.docx"))
    check("D-037: con URL pública, el enlace completo del inquilino",
          "https://plataforma.example.com/inquilino/documentos" in texto_de(rows))
    rows = escribir_msg(doc_msg(tel(1)))
    check("D-037: al propietario, su propia página de documentos",
          "https://plataforma.example.com/owner/documentos" in texto_de(rows)
          and "tu inquilino" in texto_de(rows))
    rows = escribir(c, 1, imagen=cliente.registrar_media_simulada(jpeg_con_gps(300, 200)))
    check("D-037: una foto del propietario tampoco se guarda",
          "no recibo documentos" in texto_de(rows) and DESCARGAS["n"] == 0)
    os.environ["PUBLIC_BASE_URL"] = "javascript:alert(1)"
    rows = escribir_msg(doc_msg(tel(3)))
    check("D-037: una URL pública que no es http(s) no se usa",
          "javascript" not in texto_de(rows) and "entra a la plataforma" in texto_de(rows))
    os.environ["PUBLIC_BASE_URL"] = ""
    # Dentro de un reporte: el reporte sigue; el PDF no entra.
    escribir(c, 3, boton="t_reportar")
    escribir(c, 3, "El contacto de la recámara no sirve")
    rows = escribir_msg(doc_msg(tel(3)))
    check("D-037: PDF a media pregunta -> enlace y el reporte sigue donde iba",
          "no recibo documentos" in texto_de(rows) and "Seguimos con tu reporte" in texto_de(rows)
          and estado_de(3) == "r_donde")
    check("D-037: tampoco se descargó ni se guardó", DESCARGAS["n"] == 0 and n_shared() == docs_antes)
    escribir(c, 3, "cancelar")

    print("\n== D-037 b. Una foto fuera de un reporte no se guarda ==")
    disco_antes = archivos_en_disco()
    d = SessionLocal(); n_fotos = d.query(TicketPhoto).count(); n_tk = d.query(MaintenanceTicket).count(); d.close()
    rows = escribir(c, 3, imagen=cliente.registrar_media_simulada(jpeg_con_gps(300, 200)))
    tx = texto_de(rows)
    check("D-037: foto en el menú -> no guardada, ofrece reportar y da el enlace",
          "No guardé tu foto" in tx and "Reportar problema" in tx and "Documentos" in tx)
    check("D-037: botón «Reportar problema»", '"t_reportar"' in (rows[-1].meta or ""))
    check("D-037: ni descargada ni en disco", DESCARGAS["n"] == 0 and archivos_en_disco() == disco_antes
          and (not os.path.isdir(espera) or os.listdir(espera) == []))
    d = SessionLocal()
    check("D-037: ni ticket ni foto de ticket",
          d.query(TicketPhoto).count() == n_fotos and d.query(MaintenanceTicket).count() == n_tk)
    d.close()
    check("D-037: la conversación queda en el menú", estado_de(3) == "menu")
    escribir(c, 3, boton="t_mensaje")
    rows = escribir(c, 3, imagen=cliente.registrar_media_simulada(jpeg_con_gps(300, 200)))
    check("D-037: foto al escribir al propietario -> tampoco se guarda",
          "No guardé la foto" in texto_de(rows) and DESCARGAS["n"] == 0)
    escribir(c, 3, "cancelar")
    # Dentro de un reporte las fotos SÍ se reciben, como siempre.
    escribir(c, 3, boton="t_reportar")
    escribir(c, 3, "Se rompió la manija de la puerta")
    escribir(c, 3, "Entrada")
    rows = escribir(c, 3, imagen=cliente.registrar_media_simulada(jpeg_con_gps(300, 200)))
    check("D-037: dentro de un reporte la foto sí se recibe",
          "Foto recibida (1/" in texto_de(rows) and DESCARGAS["n"] == 1)
    escribir(c, 3, "cancelar")
    check("D-037: cancelar el reporte borra la foto en espera",
          not os.path.isdir(espera) or os.listdir(espera) == [])
    # Un botón «Guardar documento» de un mensaje anterior a D-037.
    rows = escribir(c, 1, boton="d_confirmar")
    check("D-037: botón viejo del flujo de documentos -> ya no vigente",
          "ya no está vigente" in texto_de(rows))
    # Una conversación que se quedó a medio guardar un documento el día del cambio.
    viejo = os.path.join(espera, "legado.doc-pdf")
    os.makedirs(espera, exist_ok=True)
    with open(viejo, "wb") as fh: fh.write(b"%PDF")
    d = SessionLocal()
    cv = d.query(WhatsAppConversation).filter(WhatsAppConversation.phone_e164 == e164(3)).first()
    cv.state = "d_categoria"; cv.data = json.dumps({"archivo": "legado.doc-pdf"})
    cv.updated_at = datetime.now(timezone.utc).replace(tzinfo=None); d.commit(); d.close()
    rows = escribir(c, 3, "hola")
    check("D-037: conversación heredada en un estado retirado -> menú y archivo borrado",
          estado_de(3) == "menu" and not os.path.exists(viejo) and "¿En qué te ayudo?" in texto_de(rows))

    print("\n== D-037 c. Aviso de privacidad: antes del primer archivo, una sola vez ==")
    def vinc(uid):
        d = SessionLocal()
        v = (d.query(WhatsAppLink).filter(WhatsAppLink.user_id == uid,
                                          WhatsAppLink.revoked_at.is_(None)).first())
        d.expunge_all(); d.close(); return v
    check("D-037: texto corto, con conservación, borrado y enlace al aviso",
          len(T_AVISO_PRIVACIDAD) < 400 and "5 años" in T_AVISO_PRIVACIDAD
          and "borremos" in T_AVISO_PRIVACIDAD and "aurahomes.com.mx/es/aviso-de-privacidad" in T_AVISO_PRIVACIDAD)
    check("D-037: la inquilina vinculada en esta suite ya lo vio al vincularse",
          vinc(TA).privacy_notice_shown_at is not None)
    d = SessionLocal()
    tf = User(name="Fer Nueva", email="tf@example.com", account_id=None,
              password_hash=hash_password("Pass123456!"), role=RoleEnum.tenant)
    d.add(tf); d.commit(); TF = tf.id
    d.add(Lease(property_id=PA, tenant_id=TF, status=LeaseStatusEnum.active)); d.commit(); d.close()
    rows = vincular(c, TF, 11)
    conf = a(rows, e164(11))
    check("D-037: la confirmación del vínculo lleva el aviso", len(conf) == 1
          and "quedó vinculado" in conf[0].body and T_AVISO_PRIVACIDAD in conf[0].body)
    check("D-037: el mensaje con aviso cabe en el límite de Meta (botones <=1024)",
          len(conf[0].body) <= cliente.MAX_CUERPO_BOTONES)
    check("D-037: queda anotado cuándo se mostró", vinc(TF).privacy_notice_shown_at is not None)
    rows = escribir(c, 11, boton="t_reportar")
    check("D-037: ya visto -> no se repite al pedir fotos", T_AVISO_PRIVACIDAD not in texto_de(rows))
    escribir(c, 11, "cancelar")
    rows = vincular(c, TF, 11)
    check("D-037: «ya estaba vinculado» no lo repite", T_AVISO_PRIVACIDAD not in texto_de(rows))
    # Vínculo previo a D-037: nunca lo vio.
    d = SessionLocal()
    v = d.query(WhatsAppLink).filter(WhatsAppLink.user_id == TF, WhatsAppLink.revoked_at.is_(None)).first()
    v.privacy_notice_shown_at = None; d.commit(); d.close()
    rows = escribir(c, 11, "hola")
    check("D-037: el menú no lo muestra (aún no se piden fotos)", T_AVISO_PRIVACIDAD not in texto_de(rows))
    rows = escribir(c, 11, boton="t_reportar")
    tx = texto_de(a(rows, e164(11)))
    check("D-037: vínculo viejo -> el aviso sale al empezar el reporte, ANTES de la pregunta",
          T_AVISO_PRIVACIDAD in tx and tx.index(T_AVISO_PRIVACIDAD) < tx.index("Cuéntame qué pasa"))
    check("D-037: y queda anotado", vinc(TF).privacy_notice_shown_at is not None)
    escribir(c, 11, "Gotea el techo del baño")
    rows = escribir(c, 11, "Baño")
    check("D-037: la petición de fotos ya no lo repite",
          "LISTO" in texto_de(rows) and T_AVISO_PRIVACIDAD not in texto_de(rows))
    escribir(c, 11, "cancelar")
    d = SessionLocal()
    n_avisos = sum(1 for m in d.query(WhatsAppMessage).filter(WhatsAppMessage.phone_e164 == e164(11),
                   WhatsAppMessage.direction == "out").all() if T_AVISO_PRIVACIDAD in (m.body or ""))
    d.close()
    check("D-037: en total se mostró dos veces: al vincular y tras borrarlo a propósito", n_avisos == 2)
    # Conversación a media foto de un vínculo viejo (reporte empezado antes del cambio).
    d = SessionLocal()
    v = d.query(WhatsAppLink).filter(WhatsAppLink.user_id == TF, WhatsAppLink.revoked_at.is_(None)).first()
    v.privacy_notice_shown_at = None
    cv = d.query(WhatsAppConversation).filter(WhatsAppConversation.phone_e164 == e164(11)).first()
    cv.state = "r_fotos"; cv.data = json.dumps({"lease_id": None, "fotos": [], "descripcion": "x"})
    cv.updated_at = datetime.now(timezone.utc).replace(tzinfo=None); d.commit(); d.close()
    rows = escribir(c, 11, imagen=cliente.registrar_media_simulada(jpeg_con_gps(300, 200)))
    check("D-037: foto en un reporte ya empezado sin aviso -> el aviso va en la respuesta",
          T_AVISO_PRIVACIDAD in texto_de(rows) and "Foto recibida" in texto_de(rows))
    escribir(c, 11, "cancelar")
    check("D-037: el propietario no recibe el aviso al vincularse (no manda fotos)",
          vinc(OA).privacy_notice_shown_at is None)

    print("\n== D-037 d. La emergencia no espera al aviso ==")
    d = SessionLocal()
    v = d.query(WhatsAppLink).filter(WhatsAppLink.user_id == TF, WhatsAppLink.revoked_at.is_(None)).first()
    v.privacy_notice_shown_at = None; d.commit(); d.close()
    rows = escribir(c, 11, "Huele mucho a gas en la cocina")
    mios = a(rows, e164(11))
    pasos = [r for r in mios if "911" in (r.body or "")]
    aviso = [r for r in mios if T_AVISO_PRIVACIDAD in (r.body or "")]
    em = [r for r in rows if r.kind == "aviso_emergencia"]
    tk_em = ultimo_ticket()
    check("D-037: emergencia -> ticket creado igual", tk_em.priority.value == "emergencia"
          and tk_em.reported_by_user_id == TF)
    check("D-037: los pasos de seguridad salen primero y SIN el aviso",
          pasos and T_AVISO_PRIVACIDAD not in pasos[0].body and mios[0].id == pasos[0].id)
    check("D-037: el propietario fue avisado", len(em) == 1)
    check("D-037: el aviso de privacidad sale después del folio, en mensaje aparte",
          len(aviso) == 1 and aviso[0].id > pasos[-1].id and aviso[0].kind == "aviso_privacidad"
          and tk_em.public_ref in texto_de([r for r in mios if r.id < aviso[0].id]))
    rows = escribir(c, 11, imagen=cliente.registrar_media_simulada(jpeg_con_gps(300, 200)))
    d = SessionLocal()
    check("D-037: fotos tras la emergencia siguen entrando al ticket",
          d.query(TicketPhoto).filter(TicketPhoto.ticket_id == tk_em.id).count() == 1
          and T_AVISO_PRIVACIDAD not in texto_de(rows))
    d.close()
    escribir(c, 11, "LISTO")
    cliente.descargar_media = _descargar_real

    print("\n== D-037 e. B4: el aviso se anota como mostrado solo si salió ==")
    check("fue_enviado: «enviado» y «simulado» sí; «error» y «canal_apagado» no",
          cliente.fue_enviado(WhatsAppMessage(status="enviado"))
          and cliente.fue_enviado(WhatsAppMessage(status="simulado"))
          and not cliente.fue_enviado(WhatsAppMessage(status="error"))
          and not cliente.fue_enviado(WhatsAppMessage(status="canal_apagado"))
          and not cliente.fue_enviado(None))
    d = SessionLocal()
    v = d.query(WhatsAppLink).filter(WhatsAppLink.user_id == TF, WhatsAppLink.revoked_at.is_(None)).first()
    v.privacy_notice_shown_at = None; d.commit(); d.close()
    _is_mock_real = cliente.is_mock
    cliente.is_mock = lambda: False  # el envío no sale: canal apagado (sin credenciales)
    try:
        rows = escribir(c, 11, boton="t_reportar")
    finally:
        cliente.is_mock = _is_mock_real
    mios = a(rows, e164(11))
    check("B4: envío que no sale (canal apagado) -> el aviso NO queda anotado",
          mios and all(r.status == "canal_apagado" for r in mios)
          and vinc(TF).privacy_notice_shown_at is None)
    escribir(c, 11, "cancelar")
    rows = escribir(c, 11, boton="t_reportar")
    check("B4: en el siguiente envío que sí sale, el aviso se muestra y se anota",
          T_AVISO_PRIVACIDAD in texto_de(a(rows, e164(11)))
          and vinc(TF).privacy_notice_shown_at is not None)
    escribir(c, 11, "cancelar")
    # Emergencia: el aviso aparte tampoco se anota si no sale.
    d = SessionLocal()
    v = d.query(WhatsAppLink).filter(WhatsAppLink.user_id == TF, WhatsAppLink.revoked_at.is_(None)).first()
    v.privacy_notice_shown_at = None; d.commit(); d.close()
    cliente.is_mock = lambda: False
    try:
        escribir(c, 11, "Huele mucho a gas otra vez en la cocina")
    finally:
        cliente.is_mock = _is_mock_real
    check("B4: emergencia con envío que no sale -> el aviso aparte NO queda anotado",
          vinc(TF).privacy_notice_shown_at is None)
    escribir(c, 11, "LISTO")
    check("I3: el aviso ya no habla de «documentos de menores»; pide no mandar fotos de personas",
          "menores" not in T_AVISO_PRIVACIDAD and "No mandes fotos de personas." in T_AVISO_PRIVACIDAD)

    check("ninguna llamada de red tras las regresiones",
          LLAMADAS_RED == {"enviar": 0, "descargar": 0}, f"({LLAMADAS_RED})")

    print("\n== Modo de prueba con teléfonos reales (CEO, 2026-12-08) ==")
    # N3 de QA: los «teléfonos reales» de estas pruebas son del rango reservado
    # +52 555 01XX XXXX, que el modo acepta si están en la lista. Nunca uno real.
    REAL1, REAL2 = "+5255501000201", "+5255501000202"
    WA1_CON_1 = "52155501000201"         # como lo manda Meta, con el «1» de México
    ENV_MP = ("WHATSAPP_MODO_PRUEBA", "WHATSAPP_PRUEBA_NUMEROS", "WHATSAPP_PHONE_NUMBER_ID",
              "WHATSAPP_TOKEN", "DATA_MODE")
    _env_antes = {k: os.environ.get(k) for k in ENV_MP}
    def _env_mp(**vals):
        for k, v in vals.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v
    ENVIADOS, BAJADOS = [], []
    def _doble_envio(payload):
        ENVIADOS.append(payload); return f"wamid.real.{uuid.uuid4().hex}"
    def _doble_descarga(media_id, max_bytes):
        BAJADOS.append(media_id); return jpeg_con_gps(300, 200), "image/jpeg"
    def _enviar(tel_e164, texto):
        d = SessionLocal(); f = cliente.enviar_texto(d, tel_e164, texto)
        d.refresh(f); d.expunge(f); d.close(); return f
    def _salientes_de(tel_e164, desde):
        d = SessionLocal()
        r = d.query(WhatsAppMessage).filter(WhatsAppMessage.id > desde,
                                            WhatsAppMessage.phone_e164 == tel_e164).all()
        d.expunge_all(); d.close(); return r
    try:
        # 1) Credenciales puestas pero SIN modo: nada sale.
        _env_mp(WHATSAPP_PHONE_NUMBER_ID="123", WHATSAPP_TOKEN="tkn",
                WHATSAPP_PRUEBA_NUMEROS=REAL1, WHATSAPP_MODO_PRUEBA=None)
        f = _enviar(REAL1, "sin modo")
        check("modo prueba: apagado por omisión -> ni a un número de la lista sale nada",
              f.status == "simulado" and not cliente.modo_prueba_activo()
              and LLAMADAS_RED["enviar"] == 0)
        # Falta alguna condición -> sigue apagado.
        _env_mp(WHATSAPP_MODO_PRUEBA="1", WHATSAPP_PRUEBA_NUMEROS="")
        sin_lista = cliente.modo_prueba_activo()
        _env_mp(WHATSAPP_PRUEBA_NUMEROS=REAL1, WHATSAPP_TOKEN="")
        sin_cred = cliente.modo_prueba_activo()
        _env_mp(WHATSAPP_TOKEN="tkn")
        check("modo prueba: sin lista o sin credenciales no se activa",
              sin_lista is False and sin_cred is False and cliente.modo_prueba_activo())
        # N1: pedido pero incompleto -> apagado, con la causa exacta (sin números).
        import logging as _logging
        class _Captura(_logging.Handler):
            def __init__(self): super().__init__(); self.registros = []
            def emit(self, rec): self.registros.append((rec.levelno, rec.getMessage()))
        def _causa(**vals):
            viejos = {k: os.environ.get(k) for k in vals}
            _env_mp(**vals); r = cliente.estado_modo_prueba(); _env_mp(**viejos); return r
        sin_secreto = _causa(WHATSAPP_APP_SECRET="")
        vacia = _causa(WHATSAPP_PRUEBA_NUMEROS="")
        punto_y_coma = _causa(WHATSAPP_PRUEBA_NUMEROS=f"{REAL1};{REAL2}")
        con_espacios = _causa(WHATSAPP_PRUEBA_NUMEROS=f"{REAL1} {REAL2}")
        parcial = _causa(WHATSAPP_PRUEBA_NUMEROS=f"{REAL1}, abc")
        sin_token = _causa(WHATSAPP_TOKEN="")
        check("N1: falta WHATSAPP_APP_SECRET -> inactivo y lo dice",
              sin_secreto[0] is False and "WHATSAPP_APP_SECRET" in sin_secreto[1])
        check("N1: falta el token -> inactivo y lo dice",
              sin_token[0] is False and "WHATSAPP_TOKEN" in sin_token[1])
        check("N1: lista vacía -> inactivo y lo dice",
              vacia[0] is False and "vacía" in vacia[1])
        check("N1: lista separada por «;» o espacios -> inactivo, «separados por comas»",
              punto_y_coma[0] is False and con_espacios[0] is False
              and "comas" in punto_y_coma[1] and "comas" in con_espacios[1])
        check("N1: una entrada inválida entre válidas -> activo, pero avisa",
              parcial[0] is True and "1 entrada(s) inválida(s)" in parcial[1])
        check("N1: el motivo nunca incluye los números",
              all("55501000" not in m for _a, m in (sin_secreto, vacia, punto_y_coma, parcial)))
        cap = _Captura(); _logging.getLogger("aura.whatsapp").addHandler(cap)
        viejos_n1 = {"WHATSAPP_APP_SECRET": os.environ.get("WHATSAPP_APP_SECRET")}
        _env_mp(WHATSAPP_APP_SECRET="")
        try:
            with TestClient(app):
                pass
        finally:
            _env_mp(**viejos_n1); _logging.getLogger("aura.whatsapp").removeHandler(cap)
        avisos = [m for lvl, m in cap.registros if lvl == _logging.WARNING and "MODO_PRUEBA" in m]
        check("N1: el arranque avisa con WARNING y la causa exacta",
              avisos and "NO está activo" in avisos[0] and "WHATSAPP_APP_SECRET" in avisos[0]
              and "55501000" not in avisos[0], f"({cap.registros})")
        html = cad.get("/admin/whatsapp/simulador").text
        check("N1: el simulador muestra que el modo está activo",
              "Modo de prueba con teléfonos reales" in html and "ACTIVO con 1 número" in html
              and "55501000201" not in html.split("Modo de prueba con teléfonos reales")[1][:300])
        _env_mp(WHATSAPP_APP_SECRET="")
        html = cad.get("/admin/whatsapp/simulador").text
        _env_mp(**viejos_n1)
        check("N1: el simulador dice por qué no está activo",
              "inactivo: falta WHATSAPP_APP_SECRET" in html)
        check("N3: el formato con «1» también vale en el rango reservado",
              cliente.normalizar_telefono(WA1_CON_1) == REAL1
              and cliente.normalizar_telefono("+52 1 555 0100 0201") == REAL1)
        # 2) Formatos de México: con y sin el «1».
        _env_mp(WHATSAPP_PRUEBA_NUMEROS=f"+52 1 555 0100 0201 , {REAL2}")
        check("modo prueba: la lista acepta 521… y 52… y coinciden entre sí",
              cliente.es_numero_prueba(REAL1) and cliente.es_numero_prueba(WA1_CON_1)
              and cliente.es_numero_prueba("5255501000201") and cliente.es_numero_prueba(REAL2)
              and not cliente.es_numero_prueba("+5255501000203")
              and cliente.numeros_prueba() == frozenset({REAL1, REAL2}))
        _env_mp(WHATSAPP_PRUEBA_NUMEROS=REAL1)
        # 3) Con modo: solo sale a la lista.
        cliente._transporte_live = _doble_envio
        f1 = _enviar(REAL1, "hola de verdad")
        f2 = _enviar(REAL2, "a uno fuera de la lista")
        f3 = _enviar(e164(3), "al rango reservado")
        check("modo prueba: a un número de la lista sale de verdad y se registra",
              f1.status == "enviado" and f1.wa_message_id.startswith("wamid.real.")
              and len(ENVIADOS) == 1 and ENVIADOS[0]["to"] == "5255501000201"
              and f1.body == "hola de verdad")
        check("modo prueba: a cualquier otro número no sale nada (simulado)",
              f2.status == "simulado" and f3.status == "simulado" and len(ENVIADOS) == 1)
        # 4) Entrantes: fuera de la lista se ignoran sin procesar.
        antes = ultimo_id()
        r = post_webhook(c, cuerpo_de(mensaje("52155501000202", "hola, soy otro")))
        r2 = post_webhook(c, cuerpo_de(mensaje(tel(3), "hola desde el rango reservado")))
        d = SessionLocal()
        nuevos = d.query(WhatsAppMessage).filter(WhatsAppMessage.id > antes).count(); d.close()
        check("modo prueba: webhook de números fuera de la lista -> 200 y nada procesado",
              r.status_code == 200 and r2.status_code == 200 and nuevos == 0
              and len(ENVIADOS) == 1)
        r = post_webhook(c, cuerpo_de(mensaje(WA1_CON_1, "hola")), firma=False)
        check("modo prueba: la firma se sigue exigiendo (sin firma -> 401)", r.status_code == 401)
        antes = ultimo_id()
        post_webhook(c, cuerpo_de(mensaje(WA1_CON_1, "hola")))
        rows = _salientes_de(REAL1, antes)
        entrantes = [x for x in rows if x.direction == "in"]
        salientes = [x for x in rows if x.direction == "out"]
        check("modo prueba: entrante de la lista (llega como 521…) se procesa y la respuesta sale",
              len(entrantes) == 1 and salientes and all(x.status == "enviado" for x in salientes)
              and all(p["to"] == "5255501000201" for p in ENVIADOS))
        # Vincular un teléfono de la lista (en simulación solo se podía el rango reservado).
        d = SessionLocal()
        tr = User(name="Rita Real", email="rita.real@example.com", account_id=None,
                  password_hash=hash_password("Pass123456!"), role=RoleEnum.tenant)
        d.add(tr); d.commit(); TRR = tr.id
        d.add(Lease(property_id=PA, tenant_id=TRR, status=LeaseStatusEnum.active)); d.commit()
        codigo = vinculo.generar_codigo(d, d.get(User, TRR)); d.close()
        post_webhook(c, cuerpo_de(mensaje(WA1_CON_1, f"Hola {codigo}")))
        check("modo prueba: un número de la lista se puede vincular", vinc(TRR) is not None
              and vinc(TRR).phone_e164 == REAL1)
        # 5) Descarga real solo para remitentes de la lista.
        cliente._descarga_live = _doble_descarga
        datos, _m = cliente.descargar_media("media-real-1", telefono=REAL1)
        try:
            cliente.descargar_media("media-real-2", telefono=REAL2); fuera = False
        except cliente.MediaNoDisponible:
            fuera = True
        try:
            cliente.descargar_media("media-real-3"); sin_tel = False
        except cliente.MediaNoDisponible:
            sin_tel = True
        check("modo prueba: descarga real solo para la lista",
              datos and BAJADOS == ["media-real-1"] and fuera and sin_tel)
        sim = cliente.registrar_media_simulada(jpeg_con_gps(300, 200))
        check("modo prueba: las fotos del simulador siguen funcionando",
              cliente.descargar_media(sim, telefono=REAL1)[0] and BAJADOS == ["media-real-1"])
        check("modo prueba: la IA sigue apagada salvo WHATSAPP_MOCK_ALLOW_AI",
              bot.ia_permitida_en_modo() is False)
        # 6) En live el modo no habilita nada: la app no arranca.
        _env_mp(DATA_MODE="live")
        activo_live = cliente.modo_prueba_activo()
        try:
            cliente.validar_modo_prueba_al_arrancar(); arranca = True
        except RuntimeError:
            arranca = False
        _env_mp(DATA_MODE="mock")
        check("modo prueba: en live no se activa y el arranque se niega",
              activo_live is False and arranca is False)
        _env_mp(WHATSAPP_MODO_PRUEBA=None)
        cliente.validar_modo_prueba_al_arrancar()
        check("modo prueba: sin la variable, el arranque no cambia", True)
    finally:
        cliente._transporte_live = _trampa_envio
        cliente._descarga_live = _trampa_descarga
        _env_mp(**_env_antes)
    check("modo prueba: el transporte real nunca se llamó fuera del doble",
          LLAMADAS_RED == {"enviar": 0, "descargar": 0}, f"({LLAMADAS_RED})")
    check("modo prueba: ningún número real en el código del modo (solo ficticios en pruebas)",
          "WHATSAPP_PRUEBA_NUMEROS=\n" in (pathlib.Path(__file__).resolve().parent.parent
                                           / ".env.example").read_text(encoding="utf-8"))

print(f"\n{'=' * 46}\nRESULTADO: {ok} pasaron, {fail} fallaron")
sys.exit(1 if fail else 0)
