"""Expediente compartido propietario ↔ inquilino (MODULO_DOCUMENTOS.md).

Base desechable, simulación, sin red. Cubre:

- aislamiento: otro inquilino, otra cuenta, el ex inquilino al terminar su
  arrendamiento, inexistente == ajeno, y que el inquilino SIGUE sin ver un
  solo comprobante fiscal;
- validación de subida (XML, ejecutable, vacío, más de 5 MB, imagen sin EXIF,
  extensión real), tope por casa, cabeceras `attachment`;
- retirar: permisos, motivo obligatorio, la fila se queda, los bytes no;
- avisos a la otra parte (bandeja + plantilla) y que un fallo no tumba nada;
- WhatsApp: PDF del inquilino, foto que va a documentos o a reporte, selector
  de casa del propietario, cancelar, PDF durante un reporte, caducidad,
  interruptor del módulo de inquilinos, límites de los mensajes de lista;
- simulador y CSP de las pantallas nuevas;
- ni una llamada de red.
"""
import io, json, os, re, sys, tempfile, uuid, pathlib
from datetime import datetime, timedelta, timezone

TMP = tempfile.mkdtemp(prefix="aura_docs_")
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(TMP, 't.db')}"
os.environ["UPLOAD_DIR"] = os.path.join(TMP, "uploads")
os.environ["APP_ENV"] = "dev"
os.environ["DATA_MODE"] = "mock"
os.environ["TENANT_MODULE_ENABLED"] = "true"
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ["WHATSAPP_MOCK_ALLOW_AI"] = ""
SECRETO = "secreto-de-prueba"
os.environ["WHATSAPP_APP_SECRET"] = SECRETO
os.environ["WHATSAPP_VERIFY_TOKEN"] = "token-de-saludo"
os.environ["WHATSAPP_PHONE_NUMBER_ID"] = ""
os.environ["WHATSAPP_TOKEN"] = ""
os.environ["WHATSAPP_DISPLAY_NUMBER"] = ""
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient
from PIL import Image
from app.main import app
from app.db import SessionLocal
from app.auth import hash_password
from app import docstore, documentos_servicio as servicio, notificaciones
from app.models import (Account, AuditLog, Document, Lease, LeaseStatusEnum, MaintenanceTicket,
                        Message, Property, RoleEnum, SharedDocument, User, WhatsAppConversation,
                        WhatsAppMessage)
from app.scoping import scoped_documents, scoped_shared_documents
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
PDF = b"%PDF-1.4\n%prueba\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
XML = b'<?xml version="1.0"?><cfdi:Comprobante Total="100"/>'
EXE = b"MZ\x90\x00" + b"\x00" * 200

def jpeg_con_gps(w=800, h=600):
    img = Image.new("RGB", (w, h), (120, 90, 60))
    buf = io.BytesIO()
    exif = Image.Exif()
    exif[0x8825] = {1: "N", 2: (21.0, 9.0, 0.0), 3: "W", 4: (86.0, 51.0, 0.0)}
    img.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()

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

def cliente_de(email):
    cl = TestClient(app); login(cl, email); return cl

def subir_inq(cl, datos, nombre="doc.pdf", mime="application/pdf", categoria="contrato"):
    t = tok(cl, "/inquilino/documentos")
    return cl.post("/inquilino/documentos", data={"category": categoria, "csrf_token": t},
                   files={"archivo": (nombre, datos, mime)})

def subir_owner(cl, pid, datos, nombre="doc.pdf", mime="application/pdf", categoria="contrato"):
    t = tok(cl, "/owner/documentos")
    return cl.post("/owner/documentos",
                   data={"property_id": str(pid), "category": categoria, "csrf_token": t},
                   files={"archivo": (nombre, datos, mime)})

def retirar(cl, base, doc_id, motivo):
    t = tok(cl, base)
    return cl.post(f"{base}/{doc_id}/retirar", data={"motivo": motivo, "csrf_token": t})

def ultimo_doc():
    d = SessionLocal(); x = d.query(SharedDocument).order_by(SharedDocument.id.desc()).first()
    d.expunge_all(); d.close(); return x

def n_docs():
    d = SessionLocal(); n = d.query(SharedDocument).count(); d.close(); return n

def sin_codigo_en_linea(html):
    return ('style="' not in html and "onclick=" not in html and "<script>" not in html
            and "javascript:" not in html)

# --- WhatsApp ---------------------------------------------------------------
def tel(n): return f"52555010{n:05d}"
def e164(n): return "+" + tel(n)

def mensaje(frm, texto=None, boton=None, lista=None, imagen=None, documento=None,
            mime="application/pdf", nombre="archivo.pdf"):
    msg = {"from": frm, "id": f"wamid.docs.{uuid.uuid4().hex}", "timestamp": "1700000000"}
    if boton:
        msg.update(type="interactive", interactive={"type": "button_reply",
                                                    "button_reply": {"id": boton, "title": boton}})
    elif lista:
        msg.update(type="interactive", interactive={"type": "list_reply",
                                                    "list_reply": {"id": lista, "title": lista}})
    elif imagen:
        msg.update(type="image", image={"id": imagen, "mime_type": "image/jpeg",
                                        "caption": texto or ""})
    elif documento:
        msg.update(type="document", document={"id": documento, "mime_type": mime,
                                              "filename": nombre, "caption": texto or ""})
    else:
        msg.update(type="text", text={"body": texto or ""})
    return msg

def post_webhook(cl, msg):
    cuerpo = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [
        {"field": "messages", "value": {"messaging_product": "whatsapp", "messages": [msg]}}]}]}).encode()
    return cl.post("/webhooks/whatsapp", content=cuerpo,
                   headers={"content-type": "application/json",
                            "x-hub-signature-256": cliente.firmar(cuerpo, SECRETO)})

def ultimo_id():
    d = SessionLocal(); r = d.query(WhatsAppMessage.id).order_by(WhatsAppMessage.id.desc()).first(); d.close()
    return r[0] if r else 0

def escribir(cl, n, texto=None, **kw):
    antes = ultimo_id()
    r = post_webhook(cl, mensaje(tel(n), texto, **kw))
    assert r.status_code == 200, r.status_code
    d = SessionLocal()
    rows = (d.query(WhatsAppMessage).filter(WhatsAppMessage.direction == "out",
                                            WhatsAppMessage.id > antes)
            .order_by(WhatsAppMessage.id).all())
    d.expunge_all(); d.close()
    return rows

def a(rows, n): return [r for r in rows if r.phone_e164 == e164(n)]
def texto_de(rows): return "\n".join((r.body or "") for r in rows)
def meta_de(row): return json.loads(row.meta) if row.meta else {}

def estado_de(n):
    d = SessionLocal()
    cv = d.query(WhatsAppConversation).filter(WhatsAppConversation.phone_e164 == e164(n)).first()
    s = (cv.state, json.loads(cv.data or "{}")) if cv else (None, {})
    d.close(); return s

def vincular(cl, user_id, n):
    d = SessionLocal(); u = d.get(User, user_id); codigo = vinculo.generar_codigo(d, u); d.close()
    return escribir(cl, n, f"Hola {codigo}")

def pdf_media(datos=PDF, mime="application/pdf"):
    return cliente.registrar_media_simulada(datos, mime)

def espera_vacia():
    carpeta = os.path.join(os.environ["UPLOAD_DIR"], "whatsapp-pendientes")
    return not os.path.isdir(carpeta) or not [f for f in os.listdir(carpeta) if ".doc-" in f]


with TestClient(app) as c:
    db = SessionLocal()
    adm = db.query(User).filter(User.role == RoleEnum.admin).first()
    adm.email = "adm@example.com"; adm.password_hash = hash_password("Pass123456!")
    db.commit()
    ca = Account(name="Cuenta A", plan="standard", status="activa")
    cb = Account(name="Cuenta B", plan="standard", status="activa")
    cc = Account(name="Cuenta C", plan="enterprise", status="activa")
    db.add_all([ca, cb, cc]); db.commit()
    def mk(n, e, r, acc):
        u = User(name=n, email=e, password_hash=hash_password("Pass123456!"), role=r,
                 account_id=acc.id)
        db.add(u); db.commit(); db.refresh(u); return u
    oa = mk("Olga Dueña", "oa@example.com", RoleEnum.owner, ca)
    ob = mk("Omar Dueño", "ob@example.com", RoleEnum.owner, cb)
    oc = mk("Oscar Muchas Casas", "oc@example.com", RoleEnum.owner, cc)
    ta = mk("Tania Inquilina", "ta@example.com", RoleEnum.tenant, ca)
    ta2 = mk("Tito Vecino", "ta2@example.com", RoleEnum.tenant, ca)
    tb = mk("Tomás Inquilino", "tb@example.com", RoleEnum.tenant, cb)
    tx = mk("Xavi Ex Inquilino", "tx@example.com", RoleEnum.tenant, ca)
    pa1 = Property(owner_id=oa.id, account_id=ca.id, title="Casa Palmas")
    pa2 = Property(owner_id=oa.id, account_id=ca.id, title="Depto Caracol con nombre largo")
    pa3 = Property(owner_id=oa.id, account_id=ca.id, title="Casa Vacía")
    pb = Property(owner_id=ob.id, account_id=cb.id, title="Casa Brisas")
    db.add_all([pa1, pa2, pa3, pb]); db.commit()
    la = Lease(property_id=pa1.id, tenant_id=ta.id, status=LeaseStatusEnum.active)
    la2 = Lease(property_id=pa2.id, tenant_id=ta2.id, status=LeaseStatusEnum.active)
    lb = Lease(property_id=pb.id, tenant_id=tb.id, status=LeaseStatusEnum.active)
    lx = Lease(property_id=pa1.id, tenant_id=tx.id, status=LeaseStatusEnum.active)
    db.add_all([la, la2, lb, lx]); db.commit()
    # Oscar: once casas con inquilino, para el tope de la lista de WhatsApp.
    for i in range(11):
        p = Property(owner_id=oc.id, account_id=cc.id, title=f"Casa {i + 1}")
        db.add(p); db.commit()
        tt = mk(f"Inquilino {i + 1}", f"tc{i}@example.com", RoleEnum.tenant, cc)
        db.add(Lease(property_id=p.id, tenant_id=tt.id, status=LeaseStatusEnum.active)); db.commit()
    # Un comprobante fiscal en la casa de Tania: ella NO debe verlo jamás.
    fiscal = Document(property_id=pa1.id, owner_id=oa.id, account_id=ca.id,
                      file_name="factura-plomero.pdf", stored_path=None)
    db.add(fiscal); db.commit()
    OA, OB, OC, TA, TA2, TB, TX = oa.id, ob.id, oc.id, ta.id, ta2.id, tb.id, tx.id
    PA1, PA2, PA3, PB, LX = pa1.id, pa2.id, pa3.id, pb.id, lx.id
    db.close()

    coa, cob = cliente_de("oa@example.com"), cliente_de("ob@example.com")
    cta, cta2 = cliente_de("ta@example.com"), cliente_de("ta2@example.com")
    ctb, ctx = cliente_de("tb@example.com"), cliente_de("tx@example.com")

    print("== 1. Pantallas, menú y CSP ==")
    r = cta.get("/inquilino/documentos")
    check("inquilino: Documentos -> 200", r.status_code == 200, f"({r.status_code})")
    check("inquilino: enlace en el menú", 'href="/inquilino/documentos"' in r.text)
    check("inquilino: nombra su casa", "Casa Palmas" in r.text)
    check("inquilino: sin código en línea", sin_codigo_en_linea(r.text))
    r = coa.get("/owner/documentos")
    check("propietario: Documentos -> 200", r.status_code == 200, f"({r.status_code})")
    check("propietario: enlace en el menú", 'href="/owner/documentos"' in r.text)
    check("propietario: solo sus casas en el selector",
          "Casa Palmas" in r.text and "Casa Brisas" not in r.text)
    check("propietario: sin código en línea", sin_codigo_en_linea(r.text))
    check("inquilino en pantalla de propietario -> redirige",
          cta.get("/owner/documentos", follow_redirects=False).status_code == 302)

    print("\n== 2. Subida web y descarga ==")
    r = subir_inq(cta, PDF, "contrato firmado.pdf")
    doc_ta = ultimo_doc()
    check("inquilino sube un PDF", r.status_code == 200 and doc_ta is not None
          and doc_ta.property_id == PA1 and doc_ta.uploaded_by_user_id == TA)
    check("queda con fuente web, cuenta y arrendamiento",
          doc_ta.source == "web" and doc_ta.account_id is not None and doc_ta.lease_id is not None)
    check("se guarda bajo expedientes/{casa}/ con nombre uuid",
          doc_ta.stored_path.replace("\\", "/").startswith(f"expedientes/{PA1}/")
          and "contrato" not in doc_ta.stored_path)
    check("el archivo existe en disco", os.path.exists(docstore.ruta_absoluta(doc_ta.stored_path)))
    check("sha256 y tamaño", doc_ta.bytes == len(PDF) and len(doc_ta.sha256 or "") == 64)
    r = coa.get("/owner/documentos")
    check("el propietario lo ve en su lista", "contrato firmado.pdf" in r.text)
    r = coa.get(f"/owner/documentos/{doc_ta.id}/descargar")
    check("descarga del propietario -> 200 con los bytes", r.status_code == 200 and r.content == PDF)
    check("Content-Disposition: attachment", r.headers.get("content-disposition", "").startswith("attachment;"))
    check("octet-stream, nosniff y sandbox",
          r.headers.get("content-type", "").startswith("application/octet-stream")
          and r.headers.get("x-content-type-options") == "nosniff"
          and "sandbox" in r.headers.get("content-security-policy", ""))
    r = cta.get(f"/inquilino/documentos/{doc_ta.id}/descargar")
    check("descarga del inquilino -> attachment",
          r.status_code == 200 and r.headers.get("content-disposition", "").startswith("attachment;"))
    r = subir_owner(coa, PA1, PDF, "reglamento.pdf", categoria="reglamento")
    doc_oa = ultimo_doc()
    check("propietario sube a su casa", doc_oa.property_id == PA1 and doc_oa.uploaded_by_user_id == OA
          and doc_oa.category == "reglamento")
    check("el inquilino ve lo que subió el propietario", "reglamento.pdf" in cta.get("/inquilino/documentos").text)
    antes = n_docs()
    r = subir_owner(coa, PB, PDF, "intruso.pdf")
    check("propietario a casa ajena -> 404", r.status_code == 404, f"({r.status_code})")
    r = subir_owner(coa, 999999, PDF, "intruso.pdf")
    check("propietario a casa inexistente -> 404", r.status_code == 404)
    check("y no se creó nada", n_docs() == antes)
    d = SessionLocal()
    acciones = {x.action for x in d.query(AuditLog).filter(AuditLog.object_type == "shared_document").all()}
    d.close()
    check("se audita subida y descarga",
          {"shared_document.upload", "shared_document.download"} <= acciones)

    print("\n== 3. Aislamiento ==")
    def mismo_404(cl, base, did):
        r1 = cl.get(f"{base}/{did}/descargar"); r2 = cl.get(f"{base}/9999999/descargar")
        return r1.status_code == 404 and r2.status_code == 404 and r1.text == r2.text
    check("otro inquilino del mismo dueño -> 404 idéntico a inexistente",
          mismo_404(cta2, "/inquilino/documentos", doc_ta.id))
    check("inquilino de otra cuenta -> 404 idéntico", mismo_404(ctb, "/inquilino/documentos", doc_ta.id))
    check("propietario de otra cuenta -> 404 idéntico", mismo_404(cob, "/owner/documentos", doc_ta.id))
    check("otro inquilino no lo ve en su lista",
          "contrato firmado.pdf" not in cta2.get("/inquilino/documentos").text)
    check("otra cuenta no lo ve en su lista",
          "contrato firmado.pdf" not in cob.get("/owner/documentos").text)
    check("filtrar por una casa ajena da lista vacía",
          "contrato firmado.pdf" not in cob.get(f"/owner/documentos?propiedad={PA1}").text)
    r = retirar(cta2, "/inquilino/documentos", doc_ta.id, "no es mío")
    check("retirar uno ajeno -> 404", r.status_code == 404)
    r = retirar(cob, "/owner/documentos", doc_ta.id, "no es mío")
    check("otra cuenta retirando -> 404", r.status_code == 404)
    # Ex inquilino: con arrendamiento activo ve y sube; al terminar, nada.
    r = subir_inq(ctx, PDF, "acta-entrega-xavi.pdf", categoria="acta")
    doc_tx = ultimo_doc()
    check("ex inquilino, mientras vive ahí, sube", doc_tx.uploaded_by_user_id == TX)
    check("y ve el expediente", "contrato firmado.pdf" in ctx.get("/inquilino/documentos").text)
    d = SessionLocal(); d.get(Lease, LX).status = LeaseStatusEnum.ended; d.commit(); d.close()
    r = ctx.get("/inquilino/documentos")
    check("al terminar el arrendamiento ya no ve el expediente",
          "contrato firmado.pdf" not in r.text and "acta-entrega-xavi.pdf" not in r.text)
    check("ni siquiera lo que subió él", ctx.get(f"/inquilino/documentos/{doc_tx.id}/descargar").status_code == 404)
    check("ni lo de otros", ctx.get(f"/inquilino/documentos/{doc_ta.id}/descargar").status_code == 404)
    antes = n_docs()
    # Sin arrendamiento su pantalla ya no trae formulario: el token se toma
    # de otra página, como haría quien arma la petición a mano.
    t = tok(ctx, "/inquilino/perfil")
    r = ctx.post("/inquilino/documentos", data={"category": "otro", "csrf_token": t},
                 files={"archivo": ("tarde.pdf", PDF, "application/pdf")})
    check("y ya no puede subir (404, sin fila)", r.status_code == 404 and n_docs() == antes)
    check("el propietario conserva lo que subió el ex inquilino",
          coa.get(f"/owner/documentos/{doc_tx.id}/descargar").status_code == 200)
    d = SessionLocal()
    ta_u = d.get(User, TA)
    check("el inquilino SIGUE sin ver comprobantes fiscales", scoped_documents(d, ta_u).count() == 0)
    check("y el expediente no los mezcla",
          all(x.file_name != "factura-plomero.pdf" for x in scoped_shared_documents(d, ta_u).all()))
    d.close()
    check("ni aparecen en su pantalla", "factura-plomero.pdf" not in cta.get("/inquilino/documentos").text)
    # Fila con la cuenta cruzada (dato corrupto): se esconde, no se muestra.
    d = SessionLocal()
    otra = d.query(Account).filter(Account.name == "Cuenta B").first()
    raro = SharedDocument(property_id=PA1, account_id=otra.id, category="otro", file_name="cruzado.pdf",
                          stored_path=doc_ta.stored_path, uploaded_by_user_id=OA, source="web",
                          created_at=datetime.now(timezone.utc).replace(tzinfo=None))
    d.add(raro); d.commit(); RARO = raro.id; d.close()
    check("documento con cuenta distinta a la de la casa -> 404",
          coa.get(f"/owner/documentos/{RARO}/descargar").status_code == 404
          and cta.get(f"/inquilino/documentos/{RARO}/descargar").status_code == 404)

    print("\n== 4. Validación de la subida ==")
    antes = n_docs()
    r = subir_inq(cta, XML, "cfdi.xml", "application/xml")
    check("XML rechazado en el expediente", "Solo se aceptan PDF, JPG y PNG" in r.text and n_docs() == antes)
    r = subir_inq(cta, EXE, "contrato.pdf", "application/pdf")
    check("ejecutable disfrazado de PDF rechazado", "Solo se aceptan PDF, JPG y PNG" in r.text and n_docs() == antes)
    r = subir_inq(cta, b"", "vacio.pdf")
    check("archivo vacío rechazado", n_docs() == antes and r.status_code == 200)
    r = subir_inq(cta, PDF + b"0" * (docstore.MAX_DOC_BYTES + 10), "enorme.pdf")
    check("más de 5 MB rechazado", "pasa de 5 MB" in r.text and n_docs() == antes)
    r = subir_inq(cta, PDF, "contrato.exe", "application/octet-stream", categoria="inventada")
    d_exe = ultimo_doc()
    check("la extensión mostrada sale del tipo real", d_exe.file_name == "contrato.exe.pdf")
    check("categoría desconocida -> «otro»", d_exe.category == "otro")
    r = subir_inq(cta, jpeg_con_gps(), "ine.jpg", "image/jpeg", categoria="identificacion")
    d_img = ultimo_doc()
    with open(docstore.ruta_absoluta(d_img.stored_path), "rb") as fh:
        guardada = fh.read()
    check("JPG aceptado como identificación", d_img.content_type == "image/jpeg" and d_img.category == "identificacion")
    check("la imagen se guarda SIN EXIF/GPS", not Image.open(io.BytesIO(guardada)).getexif())
    check("y sin reducirla", Image.open(io.BytesIO(guardada)).size == (800, 600))
    buf = io.BytesIO(); Image.new("RGBA", (50, 40), (1, 2, 3, 128)).save(buf, format="PNG")
    r = subir_inq(cta, buf.getvalue(), "plano.png", "image/png")
    check("PNG aceptado", ultimo_doc().content_type == "image/png")

    print("\n== 5. Tope por casa ==")
    tope_real = servicio.MAX_POR_CASA
    d = SessionLocal(); activos = servicio.activos_de_casa(d, PA1); d.close()
    servicio.MAX_POR_CASA = activos + 1
    subir_owner(coa, PA1, PDF, "el-ultimo.pdf")
    antes = n_docs()
    r = subir_owner(coa, PA1, PDF, "uno-de-mas.pdf")
    check("pasado el tope se rechaza con mensaje", "ya tiene" in r.text and n_docs() == antes)
    r = subir_inq(cta, PDF, "uno-de-mas.pdf")
    check("también para el inquilino", n_docs() == antes)
    check("el tope es por casa: otra casa sí admite", subir_owner(coa, PA2, PDF, "otra-casa.pdf") is not None
          and ultimo_doc().property_id == PA2)
    ultimo_pa1 = None
    d = SessionLocal()
    ultimo_pa1 = (d.query(SharedDocument).filter(SharedDocument.property_id == PA1,
                  SharedDocument.file_name == "el-ultimo.pdf").first().id); d.close()
    retirar(coa, "/owner/documentos", ultimo_pa1, "sobraba")
    r = subir_owner(coa, PA1, PDF, "ya-cabe.pdf")
    check("retirar uno libera lugar", ultimo_doc().file_name == "ya-cabe.pdf")
    servicio.MAX_POR_CASA = tope_real

    print("\n== 6. Retirar ==")
    r = retirar(cta, "/inquilino/documentos", doc_oa.id, "no me gusta")
    d = SessionLocal(); x = d.get(SharedDocument, doc_oa.id); d.close()
    check("el inquilino NO retira lo del propietario", x.withdrawn_at is None
          and "Solo puedes retirar los documentos que subiste" in r.text)
    r = retirar(cta, "/inquilino/documentos", doc_ta.id, "")
    d = SessionLocal(); x = d.get(SharedDocument, doc_ta.id); d.close()
    check("sin motivo no se retira", x.withdrawn_at is None)
    ruta_ta = docstore.ruta_absoluta(doc_ta.stored_path)
    r = retirar(cta, "/inquilino/documentos", doc_ta.id, "subí la versión sin firmar")
    d = SessionLocal(); x = d.get(SharedDocument, doc_ta.id); d.close()
    check("el inquilino retira el suyo, con motivo", x is not None and x.withdrawn_at is not None
          and x.withdrawn_by_user_id == TA and x.withdrawn_reason == "subí la versión sin firmar")
    check("la fila se queda; los bytes se van", x is not None and not os.path.exists(ruta_ta))
    check("retirado: ya no se descarga (404)",
          cta.get(f"/inquilino/documentos/{doc_ta.id}/descargar").status_code == 404
          and coa.get(f"/owner/documentos/{doc_ta.id}/descargar").status_code == 404)
    check("retirado: no sale en las listas normales",
          "contrato firmado.pdf" not in cta.get("/inquilino/documentos").text
          and "contrato firmado.pdf" not in coa.get("/owner/documentos").text)
    r = coa.get("/owner/documentos?retirados=1")
    check("el propietario ve los retirados con motivo y autor",
          "contrato firmado.pdf" in r.text and "subí la versión sin firmar" in r.text
          and "Tania Inquilina" in r.text)
    check("retirar dos veces -> 404", retirar(cta, "/inquilino/documentos", doc_ta.id, "otra").status_code == 404)
    r = retirar(coa, "/owner/documentos", d_exe.id, "nombre raro")
    d = SessionLocal(); x = d.get(SharedDocument, d_exe.id); d.close()
    check("el propietario retira uno del inquilino", x.withdrawn_at is not None and x.withdrawn_by_user_id == OA)
    d = SessionLocal()
    n_ret = d.query(AuditLog).filter(AuditLog.action == "shared_document.withdraw").count(); d.close()
    check("se audita cada retiro", n_ret >= 3)

    print("\n== 7. Avisos a la otra parte ==")
    vincular(c, OA, 1); vincular(c, TA, 3); vincular(c, OB, 2); vincular(c, TA2, 4)
    vincular(c, OC, 5); vincular(c, TB, 6)
    antes_wa = ultimo_id()
    d = SessionLocal(); antes_msg = d.query(Message.id).order_by(Message.id.desc()).first()[0]; d.close()
    subir_inq(cta, PDF, "recibo-marzo.pdf", categoria="recibo")
    doc_rec = ultimo_doc()
    d = SessionLocal()
    m = d.query(Message).filter(Message.id > antes_msg).all()
    salida = d.query(WhatsAppMessage).filter(WhatsAppMessage.id > antes_wa,
                                             WhatsAppMessage.direction == "out").all()
    d.expunge_all(); d.close()
    check("bandeja: el propietario recibe «Documento nuevo»",
          len(m) == 1 and m[0].recipient_user_id == OA and m[0].subject == "Documento nuevo"
          and "recibo-marzo.pdf" in m[0].body and m[0].property_id == PA1)
    plant = [s for s in salida if meta_de(s).get("plantilla") == "aura_documento_nuevo"]
    check("WhatsApp: plantilla aura_documento_nuevo al propietario",
          len(plant) == 1 and plant[0].phone_e164 == e164(1))
    check("con autor, categoría y casa",
          plant and "Tania Inquilina" in plant[0].body and "Recibo de pago" in plant[0].body
          and "Casa Palmas" in plant[0].body)
    check("colgado del mensaje de la bandeja (para responder citando)",
          plant and plant[0].object_type == "message" and plant[0].object_id == m[0].id)
    antes_wa = ultimo_id()
    subir_owner(coa, PA2, PDF, "poliza.pdf", categoria="poliza")
    d = SessionLocal()
    salida = d.query(WhatsAppMessage).filter(WhatsAppMessage.id > antes_wa,
                                             WhatsAppMessage.direction == "out").all()
    d.expunge_all(); d.close()
    check("propietario sube -> avisa al inquilino de ESA casa, no al de otra",
          [s.phone_e164 for s in salida] == [e164(4)])
    # Un fallo del aviso no tumba la subida.
    real_plant, real_notif = cliente.enviar_plantilla, notificaciones.notificar_documento
    def _revienta(*a, **k): raise RuntimeError("Meta caída")
    cliente.enviar_plantilla = _revienta
    antes = n_docs()
    r = subir_inq(cta, PDF, "con-meta-caida.pdf")
    check("con la plantilla fallando, la subida se guarda", r.status_code == 200 and n_docs() == antes + 1
          and "Documento guardado" in r.text)
    cliente.enviar_plantilla = real_plant
    notificaciones.notificar_documento = _revienta
    r = subir_inq(cta, PDF, "con-aviso-roto.pdf")
    check("con el aviso entero roto, también", r.status_code == 200 and n_docs() == antes + 2)
    notificaciones.notificar_documento = real_notif
    p = cliente.PLANTILLAS["aura_documento_nuevo"]
    check("plantilla: no empieza ni termina en variable, tres variables",
          not p["cuerpo"].startswith("{{") and not p["cuerpo"].rstrip().endswith("}}")
          and all(f"{{{{{i}}}}}" in p["cuerpo"] for i in (1, 2, 3)) and len(p["ejemplo"]) == 3)

    print("\n== 8. WhatsApp: inquilino manda un PDF ==")
    rows = escribir(c, 3, documento=pdf_media(), nombre="recibo-abril.pdf")
    ids = [b["id"] for b in meta_de(a(rows, 3)[-1]).get("botones", [])]
    check("PDF en el menú: Guardar documento / Cancelar (sin reportar)",
          ids == ["d_guardar", "r_cancelar"], f"({ids})")
    check("estado d_que con el archivo apartado", estado_de(3)[0] == "d_que" and not espera_vacia())
    rows = escribir(c, 3, boton="d_guardar")
    lista = meta_de(a(rows, 3)[-1]).get("lista") or {}
    filas = lista.get("filas") or []
    check("lista de categorías (7 filas)", len(filas) == 7 and filas[0]["id"] == "d_cat_contrato")
    check("límites de Meta: <=10 filas, título <=24, botón <=20",
          len(filas) <= 10 and all(len(f["titulo"]) <= 24 for f in filas)
          and len(lista.get("boton", "")) <= 20)
    rows = escribir(c, 3, lista="d_cat_recibo")
    ult = a(rows, 3)[-1]
    check("pide confirmar nombrando categoría y casa",
          "Recibo de pago" in ult.body and "Casa Palmas" in ult.body
          and [b["id"] for b in meta_de(ult)["botones"]] == ["d_confirmar", "r_cancelar"])
    antes = n_docs()
    rows = escribir(c, 3, boton="d_confirmar")
    nuevo = ultimo_doc()
    check("se guarda con source=whatsapp", n_docs() == antes + 1 and nuevo.source == "whatsapp"
          and nuevo.category == "recibo" and nuevo.property_id == PA1
          and nuevo.uploaded_by_user_id == TA and nuevo.file_name == "recibo-abril.pdf")
    check("confirma y vuelve al menú", "Listo, guardé" in texto_de(a(rows, 3)) and estado_de(3)[0] == "menu")
    check("avisa al propietario por plantilla",
          any(meta_de(x).get("plantilla") == "aura_documento_nuevo" for x in a(rows, 1)))
    check("la carpeta de espera queda limpia", espera_vacia())
    check("el propietario lo descarga en la web",
          coa.get(f"/owner/documentos/{nuevo.id}/descargar").content == PDF)
    # Un Word por WhatsApp
    rows = escribir(c, 3, documento=pdf_media(b"PK\x03\x04zip", "application/msword"),
                    mime="application/msword", nombre="contrato.docx")
    check("Word por WhatsApp -> solo PDF, JPG o PNG",
          "Solo puedo guardar PDF, JPG o PNG" in texto_de(rows) and estado_de(3)[0] == "menu")
    rows = escribir(c, 3, documento=pdf_media(EXE), nombre="factura.pdf")
    check("«PDF» que no lo es por bytes -> rechazado al llegar",
          "No puedo guardar ese archivo" in texto_de(rows) and estado_de(3)[0] == "menu")

    print("\n== 9. WhatsApp: foto del inquilino, documento o reporte ==")
    rows = escribir(c, 3, imagen=pdf_media(jpeg_con_gps(), "image/jpeg"))
    ids = [b["id"] for b in meta_de(a(rows, 3)[-1]).get("botones", [])]
    check("foto en el menú: Guardar / Reportar / Cancelar",
          ids == ["d_guardar", "d_reportar", "r_cancelar"], f"({ids})")
    titulos = [b["titulo"] for b in meta_de(a(rows, 3)[-1])["botones"]]
    check("títulos de botón <=20", all(len(t) <= 20 for t in titulos))
    escribir(c, 3, boton="d_guardar")
    escribir(c, 3, lista="d_cat_identificacion")
    escribir(c, 3, boton="d_confirmar")
    foto_doc = ultimo_doc()
    with open(docstore.ruta_absoluta(foto_doc.stored_path), "rb") as fh:
        guardada = fh.read()
    check("la foto se guarda como documento", foto_doc.category == "identificacion"
          and foto_doc.content_type == "image/jpeg" and foto_doc.source == "whatsapp")
    check("y sin EXIF/GPS", not Image.open(io.BytesIO(guardada)).getexif())
    d = SessionLocal(); n_tk = d.query(MaintenanceTicket).count(); d.close()
    antes = n_docs()
    escribir(c, 3, imagen=pdf_media(jpeg_con_gps(), "image/jpeg"))
    rows = escribir(c, 3, boton="d_reportar")
    st, datos = estado_de(3)
    check("elegir «Reportar problema» arranca el reporte con la foto",
          "Recibí la foto" in texto_de(rows) and st == "r_que" and len(datos.get("fotos") or []) == 1)
    check("y no guarda documento", n_docs() == antes and espera_vacia())
    rows = escribir(c, 3, documento=pdf_media(), nombre="garantia.pdf")
    check("PDF durante un reporte -> «al terminar el reporte»",
          "al terminar el reporte" in texto_de(rows) and estado_de(3)[0] == "r_que")
    rows = escribir(c, 3, imagen=pdf_media(jpeg_con_gps(), "image/jpeg"))
    check("una foto dentro del reporte sigue yendo al reporte",
          estado_de(3)[0] in ("r_que", "r_donde") and len(estado_de(3)[1].get("fotos") or []) == 2)
    escribir(c, 3, "cancelar")
    d = SessionLocal(); check("ningún ticket creado por el camino", d.query(MaintenanceTicket).count() == n_tk); d.close()
    rows = escribir(c, 3, "huele a gas en la cocina", imagen=pdf_media(jpeg_con_gps(), "image/jpeg"))
    check("foto con pie de emergencia -> directo al reporte, sin preguntar",
          "911" in texto_de(rows) and estado_de(3)[0] in ("emergencia", "r_que"))
    escribir(c, 3, "cancelar")

    print("\n== 10. WhatsApp: cancelar, ocupado, emergencia y caducidad ==")
    antes = n_docs()
    escribir(c, 3, documento=pdf_media(), nombre="a-cancelar.pdf")
    escribir(c, 3, boton="d_guardar")
    rows = escribir(c, 3, documento=pdf_media(), nombre="otro.pdf")
    check("otro archivo a media conversación -> «termina primero»",
          "Termina primero" in texto_de(rows) and estado_de(3)[0] == "d_categoria")
    rows = escribir(c, 3, "cancelar")
    check("cancelar: no guardé nada, menú y espera limpia",
          "no guardé nada" in texto_de(rows) and estado_de(3)[0] == "menu"
          and espera_vacia() and n_docs() == antes)
    escribir(c, 3, documento=pdf_media(), nombre="a-cancelar.pdf")
    rows = escribir(c, 3, boton="r_cancelar")
    check("botón Cancelar también", "no guardé nada" in texto_de(rows) and espera_vacia())
    escribir(c, 3, documento=pdf_media(), nombre="x.pdf")
    escribir(c, 3, boton="d_guardar")
    rows = escribir(c, 3, "huele a gas en la sala")
    check("una emergencia a media pregunta arranca el reporte",
          estado_de(3)[0] in ("emergencia", "r_que", "r_donde") and espera_vacia())
    escribir(c, 3, "cancelar")
    escribir(c, 3, documento=pdf_media(), nombre="caduca.pdf")
    escribir(c, 3, boton="d_guardar")
    d = SessionLocal()
    cv = d.query(WhatsAppConversation).filter(WhatsAppConversation.phone_e164 == e164(3)).first()
    cv.updated_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=31)
    d.commit(); d.close()
    rows = escribir(c, 3, lista="d_cat_recibo")
    check("tras 30 minutos la conversación caduca y no guarda",
          "se cerró por inactividad" in texto_de(rows) and n_docs() == antes
          and estado_de(3)[0] == "menu" and espera_vacia())
    # Arrendamiento terminado entre la lista y el «Guardar».
    escribir(c, 4, documento=pdf_media(), nombre="tarde.pdf")
    escribir(c, 4, boton="d_guardar")
    escribir(c, 4, lista="d_cat_otro")
    d = SessionLocal()
    l2 = d.query(Lease).filter(Lease.tenant_id == TA2).first(); l2.status = LeaseStatusEnum.ended
    d.commit(); d.close()
    rows = escribir(c, 4, boton="d_confirmar")
    check("si el arrendamiento terminó antes de confirmar, no se guarda",
          "Ya no puedo guardar" in texto_de(rows) and n_docs() == antes and espera_vacia())
    rows = escribir(c, 4, documento=pdf_media(), nombre="sin-casa.pdf")
    check("sin arrendamiento activo -> no hay expediente", "arrendamiento activo" in texto_de(rows))
    d = SessionLocal()
    l2 = d.query(Lease).filter(Lease.tenant_id == TA2).first(); l2.status = LeaseStatusEnum.active
    d.commit(); d.close()

    print("\n== 11. WhatsApp: propietario y sus casas ==")
    rows = escribir(c, 1, documento=pdf_media(), nombre="poliza-2027.pdf")
    ids = [b["id"] for b in meta_de(a(rows, 1)[-1]).get("botones", [])]
    check("propietario: solo Guardar / Cancelar", ids == ["d_guardar", "r_cancelar"])
    rows = escribir(c, 1, boton="d_guardar")
    lista = meta_de(a(rows, 1)[-1]).get("lista") or {}
    filas = {f["id"]: f["titulo"] for f in lista.get("filas", [])}
    check("lista con SUS casas con inquilino activo",
          set(filas) == {f"d_casa_{PA1}", f"d_casa_{PA2}"}, f"({filas})")
    check("sin la casa vacía ni la de otra cuenta",
          f"d_casa_{PA3}" not in filas and f"d_casa_{PB}" not in filas)
    check("títulos recortados a 24", all(len(t) <= 24 for t in filas.values()))
    rows = escribir(c, 1, lista=f"d_casa_{PB}")
    check("una casa ajena forjada -> vuelve a pedir, sin avanzar",
          estado_de(1)[0] == "d_casa" and "Elige la casa" in texto_de(rows))
    escribir(c, 1, lista=f"d_casa_{PA2}")
    escribir(c, 1, lista="d_cat_poliza")
    antes = n_docs()
    rows = escribir(c, 1, boton="d_confirmar")
    nuevo = ultimo_doc()
    check("se guarda en la casa elegida", n_docs() == antes + 1 and nuevo.property_id == PA2
          and nuevo.uploaded_by_user_id == OA and nuevo.source == "whatsapp")
    check("y avisa al inquilino de esa casa",
          any(meta_de(x).get("plantilla") == "aura_documento_nuevo" for x in a(rows, 4))
          and not a(rows, 3))
    rows = escribir(c, 2, imagen=pdf_media(jpeg_con_gps(), "image/jpeg"))
    ids = [b["id"] for b in meta_de(a(rows, 2)[-1]).get("botones", [])]
    check("propietario con foto: sin «Reportar problema»", "d_reportar" not in ids)
    rows = escribir(c, 2, boton="d_guardar")
    check("una sola casa con inquilino: se elige sola",
          "Lo guardo en Casa Brisas" in texto_de(rows) and estado_de(2)[0] == "d_categoria")
    rows = escribir(c, 2, "cancelar")
    check("cancelar del propietario", "no guardé nada" in texto_de(rows) and estado_de(2)[0] == "menu")
    escribir(c, 5, documento=pdf_media(), nombre="muchas.pdf")
    rows = escribir(c, 5, boton="d_guardar")
    check("más de 10 casas con inquilino -> desde la web",
          "más de 10" in texto_de(rows) and estado_de(5)[0] == "menu" and espera_vacia())
    rows = escribir(c, 1, boton="d_confirmar")
    check("un botón viejo fuera de la conversación -> ya no vigente",
          "ya no está vigente" in texto_de(rows))

    print("\n== 12. Interruptor del módulo de inquilinos ==")
    os.environ["TENANT_MODULE_ENABLED"] = "false"
    check("web del inquilino apagada", cta.get("/inquilino/documentos").status_code == 503)
    rows = escribir(c, 3, documento=pdf_media(), nombre="apagado.pdf")
    check("WhatsApp del inquilino apagado", "no está disponible por ahora" in texto_de(rows)
          and estado_de(3)[0] == "menu")
    antes_wa = ultimo_id()
    subir_owner(coa, PA1, PDF, "con-modulo-apagado.pdf")
    d = SessionLocal()
    salida = d.query(WhatsAppMessage).filter(WhatsAppMessage.id > antes_wa,
                                             WhatsAppMessage.direction == "out").all(); d.close()
    check("el propietario sigue subiendo, sin avisar al inquilino por WhatsApp",
          ultimo_doc().file_name == "con-modulo-apagado.pdf" and not salida)
    os.environ["TENANT_MODULE_ENABLED"] = "true"

    print("\n== 13. Mensajes de lista: límites de Meta ==")
    def lanza(fn):
        try: fn(); return False
        except ValueError: return True
    d = SessionLocal()
    check("11 filas -> error", lanza(lambda: cliente.enviar_lista(d, e164(9), "x", "Elegir",
                                                                  [(str(i), "t") for i in range(11)])))
    check("título de 25 -> error", lanza(lambda: cliente.enviar_lista(d, e164(9), "x", "Elegir",
                                                                      [("a", "x" * 25)])))
    check("botón de 21 -> error", lanza(lambda: cliente.enviar_lista(d, e164(9), "x", "b" * 21,
                                                                     [("a", "ok")])))
    d.close()

    print("\n== 14. Simulador ==")
    cad = cliente_de("adm@example.com")
    t = tok(cad, f"/admin/whatsapp/simulador?tel={e164(3)}")
    r = cad.post("/admin/whatsapp/simulador", data={"tel": e164(3), "tipo": "documento",
                 "texto": "", "csrf_token": t}, files={"archivo": ("sim.pdf", PDF, "application/pdf")})
    check("simulador: enviar un PDF", r.status_code == 200 and 'value="d_guardar"' in r.text)
    t = tok(cad, f"/admin/whatsapp/simulador?tel={e164(3)}")
    r = cad.post("/admin/whatsapp/simulador", data={"tel": e164(3), "tipo": "boton",
                 "boton_id": "d_guardar", "boton_titulo": "Guardar documento", "csrf_token": t})
    check("simulador: la lista se muestra con filas pulsables",
          'name="tipo" value="lista"' in r.text and 'value="d_cat_contrato"' in r.text)
    t = tok(cad, f"/admin/whatsapp/simulador?tel={e164(3)}")
    r = cad.post("/admin/whatsapp/simulador", data={"tel": e164(3), "tipo": "lista",
                 "boton_id": "d_cat_contrato", "boton_titulo": "Contrato", "csrf_token": t})
    check("simulador: tocar una fila avanza", "¿Lo guardo?" in r.text)
    check("simulador sin código en línea", sin_codigo_en_linea(r.text))
    t = tok(cad, f"/admin/whatsapp/simulador?tel={e164(3)}")
    cad.post("/admin/whatsapp/simulador", data={"tel": e164(3), "tipo": "texto",
             "texto": "cancelar", "csrf_token": t})

    print("\n== 15. QA M1: metadatos fuera (expediente y fotos de ticket) ==")
    from fastapi import HTTPException as _HTTPExc
    from PIL import PngImagePlugin
    from app import uploads
    XMP_GPS = (b'<?xpacket begin=""?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF>'
               b'<rdf:Description exif:GPSLatitude="21,9.0N" exif:GPSLongitude="86,51.0W"/>'
               b'</rdf:RDF></x:xmpmeta><?xpacket end="w"?>')
    def jpeg_con_todo():
        img = Image.new("RGB", (640, 480), (10, 120, 200))
        exif = Image.Exif(); exif[0x010F] = "CAMARA-SECRETA"
        exif[0x8825] = {1: "N", 2: (21.0, 9.0, 0.0), 3: "W", 4: (86.0, 51.0, 0.0)}
        b = io.BytesIO()
        img.save(b, format="JPEG", exif=exif.tobytes(), xmp=XMP_GPS, comment=b"COMENTARIO-SECRETO",
                 icc_profile=b"\x00" * 128 + b"ICC-SECRETO")
        return b.getvalue()
    def sin_rastro(datos):
        return (b"GPSLatitude" not in datos and b"COMENTARIO-SECRETO" not in datos
                and b"CAMARA-SECRETA" not in datos and b"ICC-SECRETO" not in datos
                and b"xmpmeta" not in datos and not Image.open(io.BytesIO(datos)).getexif())
    entrada = jpeg_con_todo()
    check("la JPG de prueba SÍ trae XMP con GPS, comentario y EXIF",
          b"GPSLatitude" in entrada and b"COMENTARIO-SECRETO" in entrada and b"CAMARA-SECRETA" in entrada)
    _tipo, limpia = docstore.validar_expediente(entrada)
    check("expediente JPG: sin XMP/GPS, comentario, EXIF ni ICC", sin_rastro(limpia))
    pi = PngImagePlugin.PngInfo(); pi.add_text("Comment", "COMENTARIO-SECRETO")
    pi.add_itxt("XML:com.adobe.xmp", XMP_GPS.decode())
    b = io.BytesIO(); Image.new("RGBA", (64, 48), (1, 2, 3, 100)).save(b, format="PNG", pnginfo=pi)
    _tipo, limpia_png = docstore.validar_expediente(b.getvalue())
    check("expediente PNG: sin textos ni XMP, conserva transparencia",
          b"COMENTARIO-SECRETO" not in limpia_png and b"GPSLatitude" not in limpia_png
          and Image.open(io.BytesIO(limpia_png)).mode == "RGBA")
    subir_inq(cta, entrada, "ine-xmp.jpg", "image/jpeg", categoria="identificacion")
    with open(docstore.ruta_absoluta(ultimo_doc().stored_path), "rb") as fh:
        check("subida web: lo guardado en disco va limpio", sin_rastro(fh.read()))
    foto, _w, _h = uploads.recodificar_foto(entrada)
    check("foto de ticket: sin XMP/GPS, comentario, EXIF ni ICC", sin_rastro(foto))

    print("\n== 16. QA M2: bombas de descompresión -> 400, nunca 500 ==")
    def png_gris(w, h):
        b = io.BytesIO(); Image.new("L", (w, h)).save(b, format="PNG"); return b.getvalue()
    def es_400(fn, *args):
        try: fn(*args); return False, ""
        except _HTTPExc as exc: return exc.status_code == 400, str(exc.detail)
    for lado, que in ((7000, "entre 1x y 2x el tope (Pillow solo avisaría)"),
                      (9500, "más del doble (Pillow lanzaría su error)")):
        bomba = png_gris(lado, lado)
        r400, detalle = es_400(docstore.validar_expediente, bomba)
        check(f"expediente {lado}x{lado}, {que} -> 400 claro",
              r400 and "demasiado grande" in detalle, f"({detalle})")
        r400, detalle = es_400(uploads.recodificar_foto, bomba)
        check(f"foto de ticket {lado}x{lado} -> 400 claro", r400 and "demasiado grande" in detalle)
    antes = n_docs()
    r = subir_inq(cta, png_gris(9500, 9500), "bomba.png", "image/png")
    check("subida web de una bomba: mensaje, no 500, sin fila",
          r.status_code == 200 and "demasiado grande" in r.text and n_docs() == antes)
    corrupta = entrada[:200] + b"\x00" * 300
    r400, _d = es_400(docstore.validar_expediente, corrupta)
    check("JPG truncada -> 400 (expediente)", r400)
    r400, _d = es_400(uploads.recodificar_foto, corrupta)
    check("JPG truncada -> 400 (ticket)", r400)
    check("una imagen en el tope exacto sí pasa",
          docstore.validar_expediente(png_gris(1000, 1000))[0] == "png")

    print("\n== 17. QA M3: la suite no depende de la consola UTF-8 ==")
    fuente = open(__file__, encoding="utf-8").read()
    # chr() y no el literal: el propio literal haría fallar la comprobación.
    check("sin el signo menor-o-igual en las etiquetas", chr(0x2264) not in fuente)
    ejecutor = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "run_all.py"),
                    encoding="utf-8").read()
    check("run_all pasa PYTHONIOENCODING=utf-8 y escribe con errors=replace",
          '"PYTHONIOENCODING": "utf-8"' in ejecutor and 'reconfigure(errors="replace")' in ejecutor)

    print("\n== 18. QA B1: el tope por casa aguanta subidas simultáneas ==")
    import threading
    def activos(pid):
        d = SessionLocal(); n = servicio.activos_de_casa(d, pid); d.close(); return n
    def archivos(pid):
        carpeta = os.path.join(os.environ["UPLOAD_DIR"], "expedientes", str(pid))
        return len(os.listdir(carpeta)) if os.path.isdir(carpeta) else 0
    tope_real, conteo_real = servicio.MAX_POR_CASA, servicio.activos_de_casa
    servicio.MAX_POR_CASA = activos(PA2)
    servicio.activos_de_casa = lambda db, pid: 0     # la carrera: el aviso temprano no ve a nadie
    antes, antes_arch = n_docs(), archivos(PA2)
    d = SessionLocal()
    try:
        servicio.guardar(d, user=d.get(User, OA), prop=d.get(Property, PA2), categoria="otro",
                         datos=PDF, nombre="carrera.pdf")
        rechazado = False
    except _HTTPExc as exc:
        rechazado = exc.status_code == 400
    d.close()
    check("pasado el aviso temprano, el segundo conteo rechaza", rechazado and n_docs() == antes)
    check("y no deja bytes huérfanos en disco", archivos(PA2) == antes_arch)
    servicio.activos_de_casa = conteo_real
    servicio.MAX_POR_CASA = activos(PA2) + 3
    resultados = []
    def subir_en_hilo(i):
        d = SessionLocal()
        try:
            servicio.guardar(d, user=d.get(User, OA), prop=d.get(Property, PA2), categoria="otro",
                             datos=PDF, nombre=f"hilo-{i}.pdf")
            resultados.append("ok")
        except Exception as exc:  # noqa: BLE001
            resultados.append(type(exc).__name__)
        finally:
            d.close()
    hilos = [threading.Thread(target=subir_en_hilo, args=(i,)) for i in range(8)]
    for h in hilos: h.start()
    for h in hilos: h.join()
    check("8 subidas simultáneas con 3 lugares: nunca se pasa del tope",
          activos(PA2) == servicio.MAX_POR_CASA and resultados.count("ok") == 3,
          f"({activos(PA2)} activos, tope {servicio.MAX_POR_CASA}, {resultados})")
    servicio.MAX_POR_CASA = tope_real

    print("\n== 19. QA B2: un botón viejo a media conversación limpia lo apartado ==")
    for boton in ("t_tickets", "t_mensaje"):
        escribir(c, 3, documento=pdf_media(), nombre="abandonado.pdf")
        escribir(c, 3, boton="d_guardar")
        check(f"antes de «{boton}» hay un archivo apartado", not espera_vacia())
        escribir(c, 3, boton=boton)
        check(f"«{boton}» a media conversación borra el archivo apartado", espera_vacia())
        escribir(c, 3, "cancelar")
    escribir(c, 3, documento=pdf_media(), nombre="abandonado.pdf")
    escribir(c, 3, boton="t_reportar")
    check("«Reportar problema» también", espera_vacia())
    escribir(c, 3, "cancelar")

    print("\n== 20. QA B3: purga al arrancar y en cada webhook ==")
    carpeta_espera = os.path.join(os.environ["UPLOAD_DIR"], "whatsapp-pendientes")
    def envejecer(ruta, minutos):
        t_ = (datetime.now() - timedelta(minutes=minutos)).timestamp(); os.utime(ruta, (t_, t_))
    def plantar(nombre, minutos):
        ruta = os.path.join(carpeta_espera, nombre)
        with open(ruta, "wb") as fh: fh.write(b"x")
        envejecer(ruta, minutos); return ruta
    escribir(c, 3, documento=pdf_media(), nombre="se-abandona.pdf")
    apartado = os.path.join(carpeta_espera, estado_de(3)[1]["archivo"])
    d = SessionLocal()
    cv = d.query(WhatsAppConversation).filter(WhatsAppConversation.phone_e164 == e164(3)).first()
    cv.updated_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=31)
    d.commit(); d.close()
    envejecer(apartado, 31)
    huerfano_viejo = plantar("huerfano-viejo.doc-pdf", 31)
    huerfano_nuevo = plantar("huerfano-nuevo.doc-pdf", 1)
    escribir(c, 1, documento=pdf_media(), nombre="vivo.pdf")   # conversación viva del dueño
    vivo = os.path.join(carpeta_espera, estado_de(1)[1]["archivo"])
    envejecer(vivo, 20)
    d = SessionLocal(); borrados = bot.purgar_abandonadas(d, forzar=True); d.close()
    check("purga: borra lo de una conversación caducada", not os.path.exists(apartado))
    check("purga: la conversación queda en el menú, sin datos",
          estado_de(3)[0] == "menu" and "archivo" not in estado_de(3)[1])
    check("purga: borra huérfanos de más de 30 minutos", not os.path.exists(huerfano_viejo))
    check("purga: respeta un huérfano reciente (puede estar a medio apartarse)",
          os.path.exists(huerfano_nuevo))
    check("purga: respeta el archivo de una conversación viva", os.path.exists(vivo))
    rows = escribir(c, 3, "hola")
    check("quien vuelve tras la purga sabe que se cerró por inactividad",
          "se cerró por inactividad" in texto_de(rows))
    escribir(c, 1, "cancelar")
    os.remove(huerfano_nuevo)
    huerfano = plantar("huerfano-webhook.doc-pdf", 45)
    bot._ULTIMA_PURGA["t"] = 0.0
    escribir(c, 3, "hola")
    check("cada webhook purga (como mucho una vez por minuto)", not os.path.exists(huerfano))
    huerfano = plantar("huerfano-webhook-2.doc-pdf", 45)
    escribir(c, 3, "hola")
    check("y no recorre la carpeta en cada mensaje del mismo minuto", os.path.exists(huerfano))
    with TestClient(app):
        pass
    check("al arrancar la app se purga", not os.path.exists(huerfano))

    print("\n== 21. Sin red ==")
    check("ninguna llamada a Meta en simulación",
          LLAMADAS_RED == {"enviar": 0, "descargar": 0}, f"({LLAMADAS_RED})")

print("\n==============================================")
print(f"RESULTADO: {ok} pasaron, {fail} fallaron")
sys.exit(1 if fail else 0)
