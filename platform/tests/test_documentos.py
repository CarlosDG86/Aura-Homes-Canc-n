"""Expediente compartido propietario ↔ inquilino (MODULO_DOCUMENTOS.md).

Base desechable, simulación, sin red. Cubre:

- aislamiento: otro inquilino, otra cuenta, el ex inquilino al terminar su
  arrendamiento, inexistente == ajeno, y que el inquilino SIGUE sin ver un
  solo comprobante fiscal;
- validación de subida (XML, ejecutable, vacío, más de 5 MB, imagen sin EXIF,
  extensión real), tope por casa, cabeceras `attachment`;
- retirar: permisos, motivo obligatorio, la fila se queda, los bytes no;
- avisos a la otra parte (bandeja + plantilla) y que un fallo no tumba nada;
- D-037: WhatsApp ya no guarda documentos (enlace a «Documentos», nada en
  disco ni en la base), tomar foto con la cámara desde la página (y qué pasa
  si llegan dos archivos), conservación de 5 años desde el fin del contrato
  (bytes fuera, fila conservada; nada antes ni con contrato vigente);
- interruptor del módulo de inquilinos;
- correcciones de QA a la conservación: «Terminar» registra la fecha real
  (A1), borrado fallido no se marca (M2), contrato de otra casa/cuenta (B2);
- simulador y CSP de las pantallas nuevas;
- D-038: cada inquilino ve solo su contrato (A1/A2), «Solo para mí», las tres
  secciones del propietario, ligar a un contrato que no vale, migración de
  filas viejas (y doble corrida), conservación según alcance;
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
# Base desechable (no es platform-mock.db): la purga de conservacion solo
# corre al arrancar si se pide explicitamente (N2 de QA).
os.environ["CONSERVACION_PURGA_ACTIVA"] = "true"
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ["WHATSAPP_MOCK_ALLOW_AI"] = ""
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

def subir_owner(cl, pid, datos, nombre="doc.pdf", mime="application/pdf", categoria="contrato",
                destino=None):
    """`destino` (D-038): id de contrato, "privado" o, por omisión, el contrato
    activo más reciente de la casa (o "privado" si no tiene)."""
    if destino is None:
        d = SessionLocal()
        l = (d.query(Lease).filter(Lease.property_id == pid, Lease.status == LeaseStatusEnum.active)
             .order_by(Lease.id.desc()).first())
        d.close()
        destino = str(l.id) if l else "privado"
    t = tok(cl, "/owner/documentos")
    return cl.post("/owner/documentos",
                   data={"property_id": str(pid), "category": categoria, "destino": str(destino),
                         "csrf_token": t},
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
    return not os.path.isdir(carpeta) or not os.listdir(carpeta)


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
    LA, LA2, LB = la.id, la2.id, lb.id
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
    r = subir_owner(coa, PA1, PDF, "reglamento.pdf", categoria="reglamento", destino=LA)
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
    check("D-038/A2: otro inquilino ACTIVO de la misma casa no ve lo de Tania",
          "contrato firmado.pdf" not in ctx.get("/inquilino/documentos").text
          and ctx.get(f"/inquilino/documentos/{doc_ta.id}/descargar").status_code == 404)
    check("D-038/A2: y Tania no ve lo de Xavi",
          "acta-entrega-xavi.pdf" not in cta.get("/inquilino/documentos").text
          and cta.get(f"/inquilino/documentos/{doc_tx.id}/descargar").status_code == 404)
    check("y Xavi sí ve lo suyo", "acta-entrega-xavi.pdf" in ctx.get("/inquilino/documentos").text)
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

    print("\n== 5. Tope por expediente (contrato) ==")
    tope_real = servicio.MAX_POR_EXPEDIENTE
    d = SessionLocal()
    activos = servicio.activos_en_expediente(d, PA1, LA)
    privados_pa1 = servicio.activos_en_expediente(d, PA1, None); d.close()
    servicio.MAX_POR_EXPEDIENTE = activos + 1
    check("(preparación) lo privado de la casa está por debajo del tope", privados_pa1 < activos + 1)
    subir_owner(coa, PA1, PDF, "el-ultimo.pdf", destino=LA)
    antes = n_docs()
    r = subir_owner(coa, PA1, PDF, "uno-de-mas.pdf", destino=LA)
    check("pasado el tope se rechaza con mensaje", "ya tiene" in r.text and n_docs() == antes)
    r = subir_inq(cta, PDF, "uno-de-mas.pdf")
    check("también para el inquilino de ese contrato", n_docs() == antes
          and "Tu expediente ya tiene" in r.text)
    r = subir_owner(coa, PA1, PDF, "privado-cabe.pdf", destino="privado")
    check("lo privado de la MISMA casa tiene su propio tope: sí admite",
          n_docs() == antes + 1 and ultimo_doc().file_name == "privado-cabe.pdf")
    ultimo_pa1 = None
    d = SessionLocal()
    ultimo_pa1 = (d.query(SharedDocument).filter(SharedDocument.property_id == PA1,
                  SharedDocument.file_name == "el-ultimo.pdf").first().id); d.close()
    retirar(coa, "/owner/documentos", ultimo_pa1, "sobraba")
    r = subir_owner(coa, PA1, PDF, "ya-cabe.pdf")
    check("retirar uno libera lugar", ultimo_doc().file_name == "ya-cabe.pdf")
    servicio.MAX_POR_EXPEDIENTE = tope_real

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

    print("\n== 8. WhatsApp ya no guarda documentos (D-037) ==")
    def disco():
        raiz = os.environ["UPLOAD_DIR"]
        return sorted(os.path.relpath(os.path.join(r, f), raiz)
                      for r, _ds, fs in os.walk(raiz) for f in fs)
    antes, antes_disco = n_docs(), disco()
    rows = escribir(c, 3, documento=pdf_media(), nombre="recibo-abril.pdf")
    tx = texto_de(a(rows, 3))
    check("PDF del inquilino -> no se guarda y dice dónde subirlo",
          "no recibo documentos" in tx and "Documentos" in tx, f"({tx[:100]!r})")
    check("sin botones del flujo retirado",
          all(b["id"] not in ("d_guardar", "d_reportar") for b in meta_de(a(rows, 3)[-1]).get("botones", [])))
    check("ni fila en el expediente ni archivo en disco", n_docs() == antes and disco() == antes_disco)
    check("la conversación sigue en el menú", estado_de(3)[0] == "menu")
    rows = escribir(c, 3, imagen=pdf_media(jpeg_con_gps(), "image/jpeg"))
    check("foto en el menú -> no se guarda; ofrece reportar",
          "No guardé tu foto" in texto_de(a(rows, 3)) and n_docs() == antes and disco() == antes_disco)
    rows = escribir(c, 1, documento=pdf_media(), nombre="poliza-2027.pdf")
    check("PDF del propietario -> tampoco; su página es la de propietario",
          "no recibo documentos" in texto_de(a(rows, 1)) and n_docs() == antes
          and "tu inquilino" in texto_de(a(rows, 1)))
    os.environ["PUBLIC_BASE_URL"] = "https://plataforma.example.com"
    rows = escribir(c, 3, documento=pdf_media(), nombre="x.pdf")
    check("con URL pública: enlace a /inquilino/documentos",
          "https://plataforma.example.com/inquilino/documentos" in texto_de(a(rows, 3)))
    rows = escribir(c, 1, documento=pdf_media(), nombre="x.pdf")
    check("con URL pública: enlace a /owner/documentos",
          "https://plataforma.example.com/owner/documentos" in texto_de(a(rows, 1)))
    os.environ["PUBLIC_BASE_URL"] = ""
    check("el aviso de la web al otro sigue existiendo (plantilla aura_documento_nuevo)",
          "aura_documento_nuevo" in cliente.PLANTILLAS)

    print("\n== 9. Tomar foto desde la página de documentos (D-037) ==")
    def formularios(html):
        return re.findall(r'<form method="post" action="(/(?:owner|inquilino)/documentos)"[^>]*>(.*?)</form>',
                          html, re.S)
    for quien, cl, base in (("inquilino", cta, "/inquilino/documentos"),
                            ("propietario", coa, f"/owner/documentos?propiedad={PA1}")):
        html = cl.get(base).text
        forms = formularios(html)
        camara = [f for _a, f in forms if 'capture="environment"' in f]
        archivo = [f for _a, f in forms if 'accept="application/pdf,image/jpeg,image/png"' in f]
        check(f"{quien}: hay opción de cámara (accept=image/*, capture=environment)",
              len(camara) == 1 and 'accept="image/*"' in camara[0])
        check(f"{quien}: y la de elegir archivo, en otro formulario", len(archivo) == 1)
        check(f"{quien}: cada formulario manda UN solo archivo",
              all(f.count('type="file"') == 1 and "multiple" not in f for f in camara + archivo))
        check(f"{quien}: con CSRF en los dos", all("csrf_token" in f for f in camara + archivo))
        check(f"{quien}: sin código en línea", sin_codigo_en_linea(html))
        check(f"{quien}: ya no invita a mandar documentos por WhatsApp",
              "mandarlo por WhatsApp" not in html)
    def foto_de_camara():
        # Como la de un teléfono: JPEG con EXIF (marca, orientación y GPS).
        img = Image.new("RGB", (1200, 900), (30, 160, 90))
        exif = Image.Exif(); exif[0x010F] = "TelefonoX"; exif[0x0112] = 6
        exif[0x8825] = {1: "N", 2: (21.0, 9.0, 0.0), 3: "W", 4: (86.0, 51.0, 0.0)}
        b = io.BytesIO(); img.save(b, format="JPEG", exif=exif); return b.getvalue()
    antes = n_docs()
    r = subir_inq(cta, foto_de_camara(), "image.jpg", "image/jpeg", categoria="recibo")
    nuevo = ultimo_doc()
    check("foto de cámara (JPEG) del inquilino -> se guarda",
          r.status_code == 200 and n_docs() == antes + 1 and nuevo.content_type == "image/jpeg"
          and nuevo.source == "web" and nuevo.category == "recibo")
    with open(docstore.ruta_absoluta(nuevo.stored_path), "rb") as fh:
        check("y sin EXIF/GPS en disco", not Image.open(io.BytesIO(fh.read())).getexif())
    r = subir_owner(coa, PA1, foto_de_camara(), "IMG_0001.JPG", "image/jpeg")
    check("foto de cámara del propietario -> se guarda", n_docs() == antes + 2
          and ultimo_doc().uploaded_by_user_id == OA)
    b = io.BytesIO(); Image.new("RGB", (60, 40)).save(b, format="WEBP")
    r = subir_inq(cta, b.getvalue(), "foto.webp", "image/webp")
    check("una imagen que no es JPG/PNG (p. ej. WEBP) -> rechazada con mensaje",
          "Solo se aceptan PDF, JPG y PNG" in r.text and n_docs() == antes + 2)
    # Las dos opciones a la vez (una petición con dos archivos): no se guarda ninguno.
    antes_disco = disco()
    t = tok(cta, "/inquilino/documentos")
    r = cta.post("/inquilino/documentos", data={"category": "otro", "csrf_token": t},
                 files=[("archivo", ("a.pdf", PDF, "application/pdf")),
                        ("archivo", ("image.jpg", foto_de_camara(), "image/jpeg"))])
    check("dos archivos a la vez (inquilino) -> «uno a la vez», sin fila ni disco",
          r.status_code == 200 and "Sube un archivo a la vez" in r.text
          and n_docs() == antes + 2 and disco() == antes_disco)
    t = tok(coa, "/owner/documentos")
    r = coa.post("/owner/documentos", data={"property_id": str(PA1), "category": "otro",
                                            "destino": "privado", "csrf_token": t},
                 files=[("archivo", ("a.pdf", PDF, "application/pdf")),
                        ("archivo", ("image.jpg", foto_de_camara(), "image/jpeg"))])
    check("dos archivos a la vez (propietario) -> igual", "Sube un archivo a la vez" in r.text
          and n_docs() == antes + 2)
    t = tok(cta, "/inquilino/documentos")
    r = cta.post("/inquilino/documentos", data={"category": "otro", "csrf_token": t})
    check("ningún archivo -> pide uno", "Elige un archivo o toma una foto" in r.text
          and n_docs() == antes + 2)
    r = subir_owner(cob, PA1, foto_de_camara(), "image.jpg", "image/jpeg")
    check("aislamiento: foto de cámara a casa ajena -> 404", r.status_code == 404
          and n_docs() == antes + 2)

    print("\n== 10. Conservación: 5 años desde que termina el contrato (D-037) ==")
    from datetime import date
    from app import conservacion
    d = SessionLocal()
    tr = User(name="Rita Retenida", email="tr@example.com", password_hash=hash_password("Pass123456!"),
              role=RoleEnum.tenant, account_id=d.query(Account).filter(Account.name == "Cuenta A").first().id)
    d.add(tr); d.commit()
    pr = Property(owner_id=OA, account_id=tr.account_id, title="Casa Conserva")
    pv = Property(owner_id=OA, account_id=tr.account_id, title="Casa Sin Contrato")
    d.add_all([pr, pv]); d.commit()
    lr = Lease(property_id=pr.id, tenant_id=tr.id, status=LeaseStatusEnum.active)
    d.add(lr); d.commit()
    TR, PR, PV, LR = tr.id, pr.id, pv.id, lr.id
    oa_u, tr_u = d.get(User, OA), d.get(User, TR)
    doc_inq = servicio.guardar(d, user=tr_u, prop=d.get(Property, PR), categoria="contrato",
                               datos=PDF, nombre="contrato-rita.pdf")
    doc_own = servicio.guardar(d, user=oa_u, prop=d.get(Property, PR), categoria="reglamento",
                               datos=PDF, nombre="reglamento-conserva.pdf", lease=d.get(Lease, LR))
    doc_sin = servicio.guardar(d, user=oa_u, prop=d.get(Property, PV), categoria="poliza",
                               datos=PDF, nombre="poliza-sin-contrato.pdf")
    doc_ret = servicio.guardar(d, user=tr_u, prop=d.get(Property, PR), categoria="otro",
                               datos=PDF, nombre="ya-retirado.pdf")
    servicio.retirar(d, doc=doc_ret, user=tr_u, motivo="lo subí mal")
    # Fila de inquilino sin contrato en la fila: se usa su último contrato en esa casa.
    huerfano = SharedDocument(property_id=PR, account_id=tr_u.account_id, category="otro",
                              uploaded_by_user_id=TR, source="web",
                              created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                              **docstore.guardar_bytes_expediente(PDF, PR, "sin-lease.pdf"))
    d.add(huerfano); d.commit()
    # Fila anterior a D-038 (sin alcance): la migración la liga a su contrato.
    from app import migrate as _migrate
    _migrate._clasificar_documentos(SessionLocal)
    d.refresh(huerfano)
    IDS = {"inq": doc_inq.id, "own": doc_own.id, "sin": doc_sin.id, "ret": doc_ret.id,
           "huer": huerfano.id}
    check("los documentos de prueba quedaron ligados como se espera",
          doc_inq.lease_id == LR and doc_own.lease_id == LR and doc_sin.lease_id is None
          and doc_inq.scope == doc_own.scope == "contrato" and doc_sin.scope == "privado_propietario"
          and huerfano.scope == "contrato" and huerfano.lease_id == LR)
    FISCAL_ID = d.query(Document).filter(Document.file_name == "factura-plomero.pdf").first().id
    d.close()
    def doc(k):
        d = SessionLocal(); x = d.get(SharedDocument, IDS[k]); d.expunge_all(); d.close(); return x
    def en_disco(k):
        x = doc(k); return bool(x.stored_path) and os.path.exists(docstore.ruta_absoluta(x.stored_path))
    def purgar(hoy):
        d = SessionLocal(); r = conservacion.purgar_vencidos(d, hoy=hoy); d.close(); return r
    def lease_rita(**cambios):
        d = SessionLocal(); l = d.get(Lease, LR)
        for k, v in cambios.items(): setattr(l, k, v)
        d.commit(); d.close()
    LEJOS = date(2099, 1, 1)
    r = purgar(LEJOS)
    check("contrato VIGENTE: nada se purga, ni en 2099",
          r.documentos == 0 and all(en_disco(k) for k in ("inq", "own", "sin", "huer")))
    lease_rita(status=LeaseStatusEnum.ended, end_date=None)
    r = purgar(LEJOS)
    check("contrato terminado SIN fecha de fin: nada", r.documentos == 0 and en_disco("inq"))
    lease_rita(status=LeaseStatusEnum.active, end_date=date(2021, 3, 1))
    r = purgar(LEJOS)
    check("fecha de fin pasada pero contrato aún activo: nada", r.documentos == 0 and en_disco("inq"))
    lease_rita(status=LeaseStatusEnum.ended)
    r = purgar(date(2026, 2, 28))
    check("un día antes de los 5 años: nada", r.documentos == 0 and en_disco("inq"))
    ruta_inq = docstore.ruta_absoluta(doc("inq").stored_path)
    r = purgar(date(2026, 3, 1))
    x = doc("inq")
    check("a los 5 años: el del inquilino pierde los bytes", not os.path.exists(ruta_inq))
    check("la fila se conserva, retirada por «conservación vencida (D-037)» con fecha",
          x is not None and x.withdrawn_at is not None and x.withdrawn_by_user_id is None
          and x.withdrawn_reason == "conservación vencida (D-037)")
    check("el del propietario ligado al contrato, también", doc("own").withdrawn_reason
          == "conservación vencida (D-037)" and not en_disco("own"))
    check("el del inquilino sin contrato en la fila (migrado a su último contrato) también",
          doc("huer").withdrawn_reason == "conservación vencida (D-037)" and not en_disco("huer"))
    check("el del propietario SIN contrato de referencia NO se purga",
          doc("sin").withdrawn_at is None and en_disco("sin"))
    check("uno ya retirado por su autor conserva su motivo", doc("ret").withdrawn_reason == "lo subí mal")
    check("se contaron exactamente tres", r.documentos == 3, f"({r.documentos}, {r.errores})")
    d = SessionLocal(); fx = d.get(Document, FISCAL_ID); d.close()
    check("los comprobantes fiscales no se tocan (D-026 abierta)",
          fx is not None and fx.deleted_at is None)
    check("purgado: ya no se descarga (404) ni para el propietario",
          coa.get(f"/owner/documentos/{IDS['inq']}/descargar").status_code == 404)
    check("aislamiento: otra cuenta sigue con el mismo 404 que lo inexistente",
          mismo_404(cob, "/owner/documentos", IDS["inq"]) and mismo_404(cob, "/owner/documentos", IDS["sin"]))
    html = coa.get(f"/owner/documentos?retirados=1&propiedad={PR}").text
    check("el propietario ve la constancia: motivo y «la plataforma»",
          "contrato-rita.pdf" in html and "conservación vencida (D-037)" in html and "la plataforma" in html)
    d = SessionLocal()
    aud = d.query(AuditLog).filter(AuditLog.action == "conservacion.purga",
                                   AuditLog.object_type == "shared_document").count()
    d.close()
    check("cada purga queda en la bitácora", aud == 3)
    r = purgar(LEJOS)
    check("idempotente: la segunda corrida no toca nada", r.documentos == 0 and not r.errores
          and en_disco("sin"))
    # Al arrancar, con la fecha real (un contrato que terminó en 2015).
    d = SessionLocal()
    doc_v = servicio.guardar(d, user=d.get(User, OA), prop=d.get(Property, PR), categoria="otro",
                             datos=PDF, nombre="viejo.pdf")
    doc_v.lease_id = LR; doc_v.scope = "contrato"; d.commit(); IDS["v"] = doc_v.id; d.close()
    lease_rita(end_date=date(2015, 1, 31))
    with TestClient(app):
        pass
    check("al arrancar la app se aplica la conservación", doc("v").withdrawn_reason
          == "conservación vencida (D-037)" and not en_disco("v"))

    print("\n== 11. Spec y configuración ==")
    raiz = pathlib.Path(__file__).resolve().parent.parent
    ejemplo = (raiz / ".env.example").read_text(encoding="utf-8")
    check(".env.example documenta PUBLIC_BASE_URL", "PUBLIC_BASE_URL=" in ejemplo)
    modulo = (raiz.parent / "docs" / "documentos" / "MODULO_DOCUMENTOS.md").read_text(encoding="utf-8")
    check("la spec de documentos dice que por WhatsApp no se hace (D-037)",
          "no se hace, D-037" in modulo)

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

    print("\n== 13. Correcciones de QA a la conservación (D-037) ==")
    from datetime import date as _date
    from app import conservacion as _cons
    LEJOS = _date(2099, 1, 1)
    def purgar13(hoy):
        d = SessionLocal(); r = _cons.purgar_vencidos(d, hoy=hoy); d.close(); return r
    def doc13(i):
        d = SessionLocal(); x = d.get(SharedDocument, i); d.expunge_all(); d.close(); return x
    def en_disco13(i):
        x = doc13(i); return bool(x.stored_path) and os.path.exists(docstore.ruta_absoluta(x.stored_path))
    check("I1: cliente.enviar_lista y los límites de lista ya no existen",
          not hasattr(cliente, "enviar_lista") and not hasattr(cliente, "MAX_TITULO_FILA")
          and not hasattr(cliente, "MAX_FILAS_LISTA") and not hasattr(cliente, "MAX_BOTON_LISTA"))

    # A1: «Terminar» por la pantalla registra la fecha real de término.
    d = SessionLocal()
    tt = User(name="Tere Termina", email="tt@example.com", password_hash=hash_password("Pass123456!"),
              role=RoleEnum.tenant, account_id=d.get(User, OA).account_id)
    d.add(tt); d.commit()
    pt = Property(owner_id=OA, account_id=tt.account_id, title="Casa Termina")
    d.add(pt); d.commit()
    lt = Lease(property_id=pt.id, tenant_id=tt.id, status=LeaseStatusEnum.active)
    d.add(lt); d.commit()
    TT, PT, LT = tt.id, pt.id, lt.id
    doc_t = servicio.guardar(d, user=d.get(User, TT), prop=d.get(Property, PT), categoria="contrato",
                             datos=PDF, nombre="ine-tere.pdf")
    DOC_T = doc_t.id
    check("A1: un contrato vigente no tiene fecha de término", d.get(Lease, LT).terminated_at is None)
    d.close()
    antes = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=5)
    r = cob.post(f"/owner/inquilinos/{LT}/terminar",
                 data={"csrf_token": tok(cob, "/owner/inquilinos")}, follow_redirects=False)
    d = SessionLocal(); l = d.get(Lease, LT)
    check("A1: otra cuenta no puede terminarlo (404) y no registra nada",
          r.status_code == 404 and l.status == LeaseStatusEnum.active and l.terminated_at is None)
    d.close()
    r = coa.post(f"/owner/inquilinos/{LT}/terminar",
                 data={"csrf_token": tok(coa, "/owner/inquilinos")}, follow_redirects=False)
    d = SessionLocal(); l = d.get(Lease, LT); TERM = l.terminated_at
    check("A1: «Terminar» por la pantalla deja status=ended y la fecha real de término",
          r.status_code == 302 and l.status == LeaseStatusEnum.ended and TERM is not None
          and antes <= TERM <= datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=5),
          f"({r.status_code}, {l.status}, {TERM})")
    check("A1: la fecha pactada no se toca", l.end_date is None)
    aud = (d.query(AuditLog).filter(AuditLog.action == "lease.ended", AuditLog.object_id == LT)
           .order_by(AuditLog.id.desc()).first())
    check("A1: la bitácora guarda la fecha de término", aud is not None
          and "terminated_at=" in (aud.meta or ""))
    d.close()
    coa.post(f"/owner/inquilinos/{LT}/terminar",
             data={"csrf_token": tok(coa, "/owner/inquilinos")}, follow_redirects=False)
    d = SessionLocal()
    check("A1: terminar otra vez no mueve la fecha", d.get(Lease, LT).terminated_at == TERM)
    d.close()
    # Decisión del CEO (ajuste 2026-12-08): la más tardía entre pactada y real.
    hoy_term = _cons._hoy(TERM)
    aniv = _cons.sumar_anios(hoy_term, 5)
    r = purgar13(aniv - timedelta(days=1))
    check("A1: terminado por pantalla (sin fecha pactada): no se purga un día antes de 5 años "
          "del término real", doc13(DOC_T).withdrawn_at is None and en_disco13(DOC_T))
    d = SessionLocal()
    check("A1: y vence justo a los 5 años del término real (fecha de Cancún)",
          _cons.vencimiento_documento(d, d.get(SharedDocument, DOC_T)) == aniv)
    d.close()
    def fin(estado, pactada=None, real=None):
        return _cons.fin_de_contrato(Lease(status=estado, end_date=pactada, terminated_at=real))
    E, A = LeaseStatusEnum.ended, LeaseStatusEnum.active
    check("CEO: pactada ANTES que la real (se quedó de mes a mes) -> cuenta la real",
          fin(E, _date(2020, 1, 1), datetime(2026, 6, 15, 12, 0)) == _date(2026, 6, 15))
    check("CEO: real ANTES que la pactada (salió antes) -> cuenta la pactada",
          fin(E, _date(2027, 1, 1), datetime(2026, 6, 15, 12, 0)) == _date(2027, 1, 1))
    check("CEO: solo la real -> esa", fin(E, None, datetime(2026, 6, 15, 12, 0)) == _date(2026, 6, 15))
    check("CEO: solo la pactada (terminado antes de existir la columna) -> esa",
          fin(E, _date(2021, 3, 1), None) == _date(2021, 3, 1))
    check("CEO: contrato VIGENTE con pactada vencida -> no dispara",
          fin(A, _date(2020, 1, 1), None) is None)
    check("CEO: terminado sin ninguna fecha -> no dispara", fin(E) is None)
    check("CEO: el término real cuenta en fecha de Cancún (02:00 UTC del 16 = día 15)",
          fin(E, None, datetime(2026, 6, 16, 2, 0)) == _date(2026, 6, 15))

    # M2 (documentos): borrar_bytes informa y la fila solo se marca si el archivo ya no está.
    meta_a = docstore.guardar_bytes_expediente(PDF, PT, "suelto.pdf")
    ruta_a = docstore.ruta_absoluta(meta_a["stored_path"])
    check("M2: borrar_bytes -> True si lo borró", docstore.borrar_bytes(meta_a["stored_path"])
          and not os.path.exists(ruta_a))
    check("M2: borrar_bytes -> True si ya no estaba", docstore.borrar_bytes(meta_a["stored_path"]))
    check("M2: borrar_bytes -> False si la ruta se sale del almacén",
          docstore.borrar_bytes("../../fuera.pdf") is False)
    meta_b = docstore.guardar_bytes_expediente(PDF, PT, "bloqueado.pdf")
    _remove_real = os.remove
    def _bloqueado(ruta, *a, **k):
        raise PermissionError("archivo bloqueado")
    os.remove = _bloqueado
    try:
        bloqueado = docstore.borrar_bytes(meta_b["stored_path"])
    finally:
        os.remove = _remove_real
    check("M2: borrar_bytes -> False si el archivo sigue (bloqueado)", bloqueado is False
          and os.path.exists(docstore.ruta_absoluta(meta_b["stored_path"])))
    docstore.borrar_bytes(meta_b["stored_path"])
    os.remove = _bloqueado
    try:
        r = purgar13(LEJOS)
    finally:
        os.remove = _remove_real
    x = doc13(DOC_T)
    check("M2: si no se puede borrar, la fila NO queda como purgada y el PDF sigue",
          x.withdrawn_at is None and x.withdrawn_reason is None and en_disco13(DOC_T))
    check("M2: y se anota el error", any(f"shared_document {DOC_T}" in e for e in r.errores),
          f"({r.errores})")
    d = SessionLocal()
    n_aud = d.query(AuditLog).filter(AuditLog.action == "conservacion.purga",
                                     AuditLog.object_type == "shared_document",
                                     AuditLog.object_id == DOC_T).count()
    d.close()
    check("M2: sin constancia de un borrado que no pasó", n_aud == 0)
    r = purgar13(LEJOS)
    check("M2: la siguiente corrida lo reintenta y ahora sí",
          doc13(DOC_T).withdrawn_reason == "conservación vencida (D-037)" and not en_disco13(DOC_T)
          and not r.errores, f"({r.errores})")

    # B2 (documentos): contrato de referencia de otra casa o de otra cuenta -> nada.
    d = SessionLocal()
    lb_fin = Lease(property_id=PB, tenant_id=TB, status=LeaseStatusEnum.ended, end_date=_date(2010, 1, 1))
    la_otra = Lease(property_id=PA3, tenant_id=TT, status=LeaseStatusEnum.ended,
                    end_date=_date(2010, 1, 1))
    d.add_all([lb_fin, la_otra]); d.commit()
    cruz_cta = servicio.guardar(d, user=d.get(User, OA), prop=d.get(Property, PA3), categoria="otro",
                                datos=PDF, nombre="cruzado-cuenta.pdf")
    cruz_cta.lease_id = lb_fin.id; cruz_cta.scope = "contrato"
    cruz_casa = servicio.guardar(d, user=d.get(User, OA), prop=d.get(Property, PA2), categoria="otro",
                                 datos=PDF, nombre="cruzado-casa.pdf")
    cruz_casa.lease_id = la_otra.id; cruz_casa.scope = "contrato"
    # Documento cuya cuenta no cuadra con la de su casa (dato corrupto).
    cruz_fila = servicio.guardar(d, user=d.get(User, OA), prop=d.get(Property, PA3), categoria="otro",
                                 datos=PDF, nombre="cuenta-ajena.pdf")
    cruz_fila.lease_id = la_otra.id; cruz_fila.scope = "contrato"
    cruz_fila.account_id = d.get(User, OB).account_id
    d.commit()
    B2 = {"cta": cruz_cta.id, "casa": cruz_casa.id, "fila": cruz_fila.id}
    check("B2: vencimiento None si el contrato es de otra cuenta, de otra casa o la fila no cuadra",
          all(_cons.vencimiento_documento(d, d.get(SharedDocument, i)) is None for i in B2.values()))
    d.close()
    r = purgar13(LEJOS)
    check("B2: contrato de referencia de OTRA cuenta -> no se purga",
          doc13(B2["cta"]).withdrawn_at is None and en_disco13(B2["cta"]))
    check("B2: contrato de referencia de OTRA casa de la misma cuenta -> no se purga",
          doc13(B2["casa"]).withdrawn_at is None and en_disco13(B2["casa"]))
    check("B2: documento cuya cuenta no es la de su casa -> no se purga",
          doc13(B2["fila"]).withdrawn_at is None and en_disco13(B2["fila"]))

    # Renovaciones (CEO, ajuste 2026-12-08): reinician el plazo.
    d = SessionLocal()
    tn = User(name="Nora Renueva", email="tn@example.com", password_hash=hash_password("Pass123456!"),
              role=RoleEnum.tenant, account_id=d.get(User, OA).account_id)
    d.add(tn); d.commit()
    pn = Property(owner_id=OA, account_id=tn.account_id, title="Casa Renueva")
    po = Property(owner_id=OA, account_id=tn.account_id, title="Casa Otra de Nora")
    d.add_all([pn, po]); d.commit()
    l1 = Lease(property_id=pn.id, tenant_id=tn.id, status=LeaseStatusEnum.active)
    d.add(l1); d.commit()
    doc_n = servicio.guardar(d, user=d.get(User, tn.id), prop=d.get(Property, pn.id),
                             categoria="contrato", datos=PDF, nombre="ine-nora.pdf")
    DOC_N, PN, PO, TN, L1 = doc_n.id, pn.id, po.id, tn.id, l1.id
    l1 = d.get(Lease, L1); l1.status = LeaseStatusEnum.ended; l1.end_date = _date(2015, 1, 31)
    d.add(Lease(property_id=PO, tenant_id=TN, status=LeaseStatusEnum.active)); d.commit()
    check("renovación: un contrato vigente del mismo inquilino en OTRA casa no cuenta",
          _cons.vencimiento_documento(d, d.get(SharedDocument, DOC_N)) == _date(2020, 1, 31))
    l2 = Lease(property_id=PN, tenant_id=TN, status=LeaseStatusEnum.active)
    d.add(l2); d.commit(); L2 = l2.id
    check("renovación VIGENTE en la misma casa: no vence", doc_n.lease_id == L1
          and _cons.vencimiento_documento(d, d.get(SharedDocument, DOC_N)) is None)
    d.close()
    purgar13(LEJOS)
    check("renovación VIGENTE en la misma casa: no se purga aunque el contrato del documento "
          "venció hace años", doc13(DOC_N).withdrawn_at is None and en_disco13(DOC_N))
    d = SessionLocal(); l2 = d.get(Lease, L2)
    l2.status = LeaseStatusEnum.ended; l2.end_date = _date(2020, 6, 30); d.commit()
    check("renovación terminada: el plazo cuenta desde el fin del contrato más reciente",
          _cons.vencimiento_documento(d, d.get(SharedDocument, DOC_N)) == _date(2025, 6, 30))
    d.close()
    purgar13(_date(2025, 6, 29))
    check("renovación terminada: un día antes del nuevo plazo, no se purga",
          doc13(DOC_N).withdrawn_at is None and en_disco13(DOC_N))
    purgar13(_date(2025, 6, 30))
    check("renovación terminada: al cumplirse el nuevo plazo, sí",
          doc13(DOC_N).withdrawn_reason == "conservación vencida (D-037)" and not en_disco13(DOC_N))

    print("\n== 14. Simulador ==")
    cad = cliente_de("adm@example.com")
    t = tok(cad, f"/admin/whatsapp/simulador?tel={e164(3)}")
    antes = n_docs()
    r = cad.post("/admin/whatsapp/simulador", data={"tel": e164(3), "tipo": "documento",
                 "texto": "", "csrf_token": t}, files={"archivo": ("sim.pdf", PDF, "application/pdf")})
    check("simulador: un PDF recibe la respuesta de D-037 y no se guarda",
          r.status_code == 200 and "no recibo documentos" in r.text
          and 'value="d_guardar"' not in r.text and n_docs() == antes)
    check("simulador sin código en línea", sin_codigo_en_linea(r.text))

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

    print("\n== 18. QA B1: el tope («Solo para mí» de la casa) aguanta subidas simultáneas ==")
    import threading
    def activos(pid):
        d = SessionLocal(); n = servicio.activos_en_expediente(d, pid, None); d.close(); return n
    def archivos(pid):
        carpeta = os.path.join(os.environ["UPLOAD_DIR"], "expedientes", str(pid))
        return len(os.listdir(carpeta)) if os.path.isdir(carpeta) else 0
    tope_real, conteo_real = servicio.MAX_POR_EXPEDIENTE, servicio.activos_en_expediente
    servicio.MAX_POR_EXPEDIENTE = activos(PA2)
    servicio.activos_en_expediente = lambda db, pid, lid: 0   # la carrera: el aviso temprano no ve a nadie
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
    servicio.activos_en_expediente = conteo_real
    servicio.MAX_POR_EXPEDIENTE = activos(PA2) + 3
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
          activos(PA2) == servicio.MAX_POR_EXPEDIENTE and resultados.count("ok") == 3,
          f"({activos(PA2)} activos, tope {servicio.MAX_POR_EXPEDIENTE}, {resultados})")
    servicio.MAX_POR_EXPEDIENTE = tope_real

    print("\n== 19. QA B2: un botón del menú a media conversación limpia lo apartado ==")
    for boton in ("t_tickets", "t_mensaje"):
        escribir(c, 3, boton="t_reportar")
        escribir(c, 3, imagen=pdf_media(jpeg_con_gps(), "image/jpeg"))
        check(f"antes de «{boton}» hay una foto de reporte apartada", not espera_vacia())
        escribir(c, 3, boton=boton)
        check(f"«{boton}» a media conversación borra la foto apartada", espera_vacia())
        escribir(c, 3, "cancelar")

    print("\n== 20. QA B3: purga al arrancar y en cada webhook ==")
    carpeta_espera = os.path.join(os.environ["UPLOAD_DIR"], "whatsapp-pendientes")
    os.makedirs(carpeta_espera, exist_ok=True)
    def envejecer(ruta, minutos):
        t_ = (datetime.now() - timedelta(minutes=minutos)).timestamp(); os.utime(ruta, (t_, t_))
    def plantar(nombre, minutos):
        ruta = os.path.join(carpeta_espera, nombre)
        with open(ruta, "wb") as fh: fh.write(b"x")
        envejecer(ruta, minutos); return ruta
    escribir(c, 3, boton="t_reportar")
    escribir(c, 3, imagen=pdf_media(jpeg_con_gps(), "image/jpeg"))
    apartado = os.path.join(carpeta_espera, estado_de(3)[1]["fotos"][0])
    d = SessionLocal()
    cv = d.query(WhatsAppConversation).filter(WhatsAppConversation.phone_e164 == e164(3)).first()
    cv.updated_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=31)
    d.commit(); d.close()
    envejecer(apartado, 31)
    huerfano_viejo = plantar("huerfano-viejo.jpg", 31)
    huerfano_nuevo = plantar("huerfano-nuevo.jpg", 1)
    escribir(c, 4, boton="t_reportar")                       # conversación viva de otro inquilino
    escribir(c, 4, imagen=pdf_media(jpeg_con_gps(), "image/jpeg"))
    vivo = os.path.join(carpeta_espera, estado_de(4)[1]["fotos"][0])
    envejecer(vivo, 20)
    d = SessionLocal(); borrados = bot.purgar_abandonadas(d, forzar=True); d.close()
    check("purga: borra lo de una conversación caducada", not os.path.exists(apartado))
    check("purga: la conversación queda en el menú, sin datos",
          estado_de(3)[0] == "menu" and "fotos" not in estado_de(3)[1])
    check("purga: borra huérfanos de más de 30 minutos", not os.path.exists(huerfano_viejo))
    check("purga: respeta un huérfano reciente (puede estar a medio apartarse)",
          os.path.exists(huerfano_nuevo))
    check("purga: respeta la foto de una conversación viva", os.path.exists(vivo))
    rows = escribir(c, 3, "hola")
    check("quien vuelve tras la purga sabe que se cerró por inactividad",
          "se cerró por inactividad" in texto_de(rows))
    escribir(c, 4, "cancelar")
    os.remove(huerfano_nuevo)
    huerfano = plantar("huerfano-webhook.jpg", 45)
    bot._ULTIMA_PURGA["t"] = 0.0
    escribir(c, 3, "hola")
    check("cada webhook purga (como mucho una vez por minuto)", not os.path.exists(huerfano))
    huerfano = plantar("huerfano-webhook-2.jpg", 45)
    escribir(c, 3, "hola")
    check("y no recorre la carpeta en cada mensaje del mismo minuto", os.path.exists(huerfano))
    with TestClient(app):
        pass
    check("al arrancar la app se purga", not os.path.exists(huerfano))

    print("\n== 22. D-038: cada inquilino ve solo los documentos de su contrato ==")
    from datetime import date as _d
    from app import conservacion as _c38, migrate as _m38
    d = SessionLocal()
    cd_ = Account(name="Cuenta D", plan="standard", status="activa")
    ce_ = Account(name="Cuenta E", plan="standard", status="activa")
    d.add_all([cd_, ce_]); d.commit()
    def mk38(n, e, r, acc):
        u = User(name=n, email=e, password_hash=hash_password("Pass123456!"), role=r, account_id=acc.id)
        d.add(u); d.commit(); d.refresh(u); return u
    od = mk38("Dora Dueña", "od@example.com", RoleEnum.owner, cd_)
    oe = mk38("Elias Dueño", "oe@example.com", RoleEnum.owner, ce_)
    ana = mk38("Ana Anterior", "ana@example.com", RoleEnum.tenant, cd_)
    beto = mk38("Beto Nuevo", "beto@example.com", RoleEnum.tenant, cd_)
    te = mk38("Teo Otra Cuenta", "te@example.com", RoleEnum.tenant, ce_)
    pd1 = Property(owner_id=od.id, account_id=cd_.id, title="Casa Coral")
    pd2 = Property(owner_id=od.id, account_id=cd_.id, title="Casa Sola")
    pe = Property(owner_id=oe.id, account_id=ce_.id, title="Casa Elias")
    d.add_all([pd1, pd2, pe]); d.commit()
    l_ana = Lease(property_id=pd1.id, tenant_id=ana.id, status=LeaseStatusEnum.active,
                  start_date=_d(2025, 1, 1))
    l_te = Lease(property_id=pe.id, tenant_id=te.id, status=LeaseStatusEnum.active)
    d.add_all([l_ana, l_te]); d.commit()
    OD, OE, ANA, BETO, TE = od.id, oe.id, ana.id, beto.id, te.id
    PD1, PD2, PE, L_ANA, L_TE = pd1.id, pd2.id, pe.id, l_ana.id, l_te.id
    d.close()
    cod, coe = cliente_de("od@example.com"), cliente_de("oe@example.com")
    cana, cte = cliente_de("ana@example.com"), cliente_de("te@example.com")
    def por_nombre(nombre):
        d = SessionLocal(); x = d.query(SharedDocument).filter(SharedDocument.file_name == nombre).first()
        d.expunge_all(); d.close(); return x
    def mensajes_a(uid, desde):
        d = SessionLocal()
        n = d.query(Message).filter(Message.recipient_user_id == uid, Message.id > desde).count()
        d.close(); return n
    def ultimo_msg():
        d = SessionLocal(); r = d.query(Message.id).order_by(Message.id.desc()).first(); d.close()
        return r[0] if r else 0

    subir_inq(cana, PDF, "INE_Ana.pdf", categoria="identificacion")
    subir_inq(cana, PDF, "recibo_Ana.pdf", categoria="recibo")
    m0 = ultimo_msg()
    subir_owner(cod, PD1, PDF, "reglamento_Ana.pdf", categoria="reglamento", destino=L_ANA)
    check("propietario «Para el inquilino actual» -> avisa a ese inquilino", mensajes_a(ANA, m0) == 1)
    m0 = ultimo_msg()
    r = subir_owner(cod, PD1, PDF, "notas_privadas.pdf", categoria="otro", destino="privado")
    check("«Solo para mí» -> no avisa a ningún inquilino", mensajes_a(ANA, m0) == 0
          and "solo para ti" in r.text)
    ine_ana, priv = por_nombre("INE_Ana.pdf"), por_nombre("notas_privadas.pdf")
    regl_ana = por_nombre("reglamento_Ana.pdf")
    check("lo del inquilino queda en su contrato", ine_ana.scope == "contrato" and ine_ana.lease_id == L_ANA)
    check("lo ligado por el propietario, en ese contrato",
          regl_ana.scope == "contrato" and regl_ana.lease_id == L_ANA)
    check("«Solo para mí» queda privado y sin contrato",
          priv.scope == "privado_propietario" and priv.lease_id is None)
    html = cana.get("/inquilino/documentos").text
    check("Ana ve lo suyo y lo que el propietario ligó a su contrato",
          "INE_Ana.pdf" in html and "reglamento_Ana.pdf" in html)
    check("«Solo para mí» es invisible para el inquilino (lista)", "notas_privadas.pdf" not in html)
    check("«Solo para mí»: descargar -> 404 idéntico a inexistente",
          mismo_404(cana, "/inquilino/documentos", priv.id))
    check("«Solo para mí»: retirar -> 404",
          retirar(cana, "/inquilino/documentos", priv.id, "x").status_code == 404)
    check("sin código en línea (inquilino)", sin_codigo_en_linea(html))

    # Ana termina; entra Beto a la misma casa.
    r = cod.post(f"/owner/inquilinos/{L_ANA}/terminar",
                 data={"csrf_token": tok(cod, "/owner/inquilinos")}, follow_redirects=False)
    check("terminar el contrato de Ana", r.status_code == 302)
    d = SessionLocal()
    l_beto = Lease(property_id=PD1, tenant_id=BETO, status=LeaseStatusEnum.active, start_date=_d(2026, 12, 1))
    d.add(l_beto); d.commit(); L_BETO = l_beto.id; d.close()
    cbeto = cliente_de("beto@example.com")
    html = cbeto.get("/inquilino/documentos").text
    check("A1: Beto, inquilino nuevo, NO ve la INE de Ana ni nada de su contrato",
          "INE_Ana.pdf" not in html and "recibo_Ana.pdf" not in html and "reglamento_Ana.pdf" not in html)
    check("A1: ni lo privado del propietario", "notas_privadas.pdf" not in html)
    check("A1: descargar la INE de Ana -> 404 idéntico a inexistente",
          mismo_404(cbeto, "/inquilino/documentos", ine_ana.id))
    check("A1: retirarla -> 404", retirar(cbeto, "/inquilino/documentos", ine_ana.id, "x").status_code == 404)
    d = SessionLocal()
    check("A1: el alcance de Beto no incluye nada de Ana",
          {x.id for x in scoped_shared_documents(d, d.get(User, BETO), include_withdrawn=True).all()}
          .isdisjoint({ine_ana.id, regl_ana.id, priv.id}))
    d.close()
    subir_inq(cbeto, PDF, "INE_Beto.pdf", categoria="identificacion")
    m0 = ultimo_msg()
    subir_owner(cod, PD1, PDF, "contrato_Beto.pdf", destino=L_BETO)
    check("lo del propietario para Beto avisa solo a Beto",
          mensajes_a(BETO, m0) == 1 and mensajes_a(ANA, m0) == 0)
    ine_beto = por_nombre("INE_Beto.pdf")
    check("Beto ve lo suyo", "INE_Beto.pdf" in cbeto.get("/inquilino/documentos").text
          and cbeto.get(f"/inquilino/documentos/{ine_beto.id}/descargar").status_code == 200)
    check("Ana (contrato terminado) no ve lo de Beto ni lo suyo",
          mismo_404(cana, "/inquilino/documentos", ine_beto.id)
          and mismo_404(cana, "/inquilino/documentos", ine_ana.id))

    # Propietario: tres secciones.
    html = cod.get(f"/owner/documentos?propiedad={PD1}").text
    i_act, i_priv, i_ant = (html.find("Inquilino actual: Beto Nuevo"), html.find("<h3>Solo para mí</h3>"),
                            html.find("<h3>Inquilinos anteriores</h3>"))
    check("propietario: las tres secciones, en orden", -1 < i_act < i_priv < i_ant, f"({i_act},{i_priv},{i_ant})")
    check("propietario: lo de Beto en «Inquilino actual»",
          i_act < html.find("INE_Beto.pdf") < i_priv and i_act < html.find("contrato_Beto.pdf") < i_priv)
    check("propietario: lo privado en «Solo para mí»", i_priv < html.find("notas_privadas.pdf") < i_ant)
    check("propietario: lo de Ana en «Inquilinos anteriores», con su nombre y fechas",
          i_ant < html.find("Ana Anterior") < html.find("INE_Ana.pdf")
          and "del 01/01/2025" in html[i_ant:])
    check("propietario: sin código en línea", sin_codigo_en_linea(html))
    forms = re.findall(r'<select name="destino" required>(.*?)</select>', html, re.S)
    check("formulario: «Para el inquilino actual» apunta al contrato de Beto, no al de Ana",
          forms and all(f'value="{L_BETO}"' in f and f'value="{L_ANA}"' not in f
                        and 'value="privado"' in f for f in forms))
    html2 = cod.get(f"/owner/documentos?propiedad={PD2}").text
    check("casa sin contrato vigente: la opción «inquilino actual» no aparece",
          "Para el inquilino actual" not in html2 and 'value="privado"' in html2)
    check("propietario descarga lo de un inquilino anterior",
          cod.get(f"/owner/documentos/{ine_ana.id}/descargar").status_code == 200)

    # Ligar a un contrato que no vale.
    def intento(cl, pid, destino):
        antes = n_docs(); r = subir_owner(cl, pid, PDF, "intento.pdf", destino=destino)
        return r, n_docs() == antes
    r, nada = intento(cod, PD1, L_ANA)
    check("no se puede ligar a un contrato TERMINADO (mensaje, sin fila)",
          r.status_code == 200 and "ya no está vigente" in r.text and nada)
    r, nada = intento(cod, PD2, L_BETO)
    check("no se puede ligar a un contrato de OTRA casa (mensaje, sin fila)",
          "ya no está vigente" in r.text and nada)
    r, nada = intento(cod, PD1, L_TE)
    check("contrato de OTRA cuenta -> 404, sin fila", r.status_code == 404 and nada)
    r, nada = intento(cod, PD1, 9999999)
    check("contrato inexistente -> 404, sin fila", r.status_code == 404 and nada)
    r, nada = intento(coe, PD1, L_TE)
    check("otra cuenta subiendo a esta casa con su contrato -> 404, sin fila", r.status_code == 404 and nada)
    r, nada = intento(cod, PD1, "")
    check("sin elegir destino -> pide elegir, sin fila", "Elige para quién es" in r.text and nada)
    r, nada = intento(cod, PD1, "lease-1 OR 1=1")
    check("destino basura -> pide elegir, sin fila", "Elige para quién es" in r.text and nada)
    # B1 de QA: lo que parece número pero no es un id posible -> 404 como inexistente, nunca 500.
    _r404 = subir_owner(cod, PD1, PDF, "x.pdf", destino=9999999)
    for malo, que in (("²", "superindice U+00B2"), ("1" * 23, "de 23 digitos"),
                      ("١", "digito arabe U+0661"), ("1234567890", "de 10 digitos")):
        r, nada = intento(cod, PD1, malo)
        check(f"B1: destino {que} -> 404 idéntico a contrato inexistente, sin fila",
              r.status_code == 404 and r.text == _r404.text and nada, f"({r.status_code})")
    d = SessionLocal()
    try:
        servicio.guardar(d, user=d.get(User, OD), prop=d.get(Property, PD2), categoria="otro",
                         datos=PDF, nombre="x.pdf", lease=d.get(Lease, L_BETO))
        rechazo = False
    except Exception as exc:  # noqa: BLE001
        rechazo = getattr(exc, "status_code", None) == 400
    d.close()
    check("el servicio también lo rechaza (defensa en profundidad)", rechazo)

    # Aislamiento entre cuentas.
    check("otra cuenta (propietario): 404 idéntico para contrato, privado y anterior",
          all(mismo_404(coe, "/owner/documentos", x) for x in (ine_beto.id, priv.id, ine_ana.id)))
    check("otra cuenta (inquilino): 404 idéntico",
          all(mismo_404(cte, "/inquilino/documentos", x) for x in (ine_beto.id, priv.id, ine_ana.id)))
    check("otra cuenta no ve nada en su pantalla",
          "INE_Beto.pdf" not in coe.get("/owner/documentos").text
          and "notas_privadas.pdf" not in coe.get(f"/owner/documentos?propiedad={PD1}").text)

    # Retirar un documento de un inquilino anterior: con motivo, la fila se queda.
    retirar(cod, "/owner/documentos", ine_ana.id, "ya no hace falta")
    x = por_nombre("INE_Ana.pdf")
    check("el propietario retira uno anterior con motivo; la fila se conserva",
          x is not None and x.withdrawn_at is not None and x.withdrawn_reason == "ya no hace falta")

    # WhatsApp: solo da el enlace; nada de nombres ni conteos ajenos.
    vincular(c, BETO, 7)
    rows = escribir(c, 7, documento=pdf_media(), nombre="otra.pdf")
    tx_ = texto_de(a(rows, 7))
    check("WhatsApp: el bot da el enlace sin listar documentos de nadie",
          "Documentos" in tx_ and "INE_Ana" not in tx_ and "notas_privadas" not in tx_
          and "reglamento_Ana" not in tx_)
    antes_wa = ultimo_id()
    subir_owner(cod, PD1, PDF, "privado2.pdf", destino="privado")
    d = SessionLocal()
    plant = d.query(WhatsAppMessage).filter(WhatsAppMessage.id > antes_wa,
                                            WhatsAppMessage.direction == "out").count(); d.close()
    check("WhatsApp: «Solo para mí» no manda plantilla al inquilino", plant == 0)
    antes_wa = ultimo_id()
    subir_owner(cod, PD1, PDF, "para-beto.pdf", destino=L_BETO)
    d = SessionLocal()
    salida = [w.phone_e164 for w in d.query(WhatsAppMessage).filter(
        WhatsAppMessage.id > antes_wa, WhatsAppMessage.direction == "out").all()]; d.close()
    check("WhatsApp: ligado a Beto -> plantilla solo a Beto", salida == [e164(7)], f"({salida})")

    print("\n== 23. D-038: migración de las filas que ya existían ==")
    d = SessionLocal()
    cuenta_d = d.get(User, OD).account_id
    def inq38(n, e):
        u = User(name=n, email=e, password_hash=hash_password("Pass123456!"), role=RoleEnum.tenant,
                 account_id=cuenta_d)
        d.add(u); d.commit(); return u
    mara, nico, quique, rosa = (inq38("Mara", "mara@example.com"), inq38("Nico", "nico@example.com"),
                                inq38("Quique", "quique@example.com"), inq38("Rosa", "rosa@example.com"))
    pm = Property(owner_id=OD, account_id=cuenta_d, title="Casa Migra")
    pq = Property(owner_id=OD, account_id=cuenta_d, title="Casa Sin Fechas")
    pr_ = Property(owner_id=OD, account_id=cuenta_d, title="Casa Una Sola")
    d.add_all([pm, pq, pr_]); d.commit()
    m1 = Lease(property_id=pm.id, tenant_id=mara.id, status=LeaseStatusEnum.ended,
               terminated_at=datetime(2025, 1, 1, 12))
    m1b = Lease(property_id=pm.id, tenant_id=mara.id, status=LeaseStatusEnum.ended,
                terminated_at=datetime(2026, 1, 1, 12))
    d.add_all([m1, m1b]); d.commit()
    m2 = Lease(property_id=pm.id, tenant_id=nico.id, status=LeaseStatusEnum.active)
    q1 = Lease(property_id=pq.id, tenant_id=quique.id, status=LeaseStatusEnum.ended)  # sin fechas
    d.add_all([m2, q1]); d.commit()
    q2 = Lease(property_id=pq.id, tenant_id=rosa.id, status=LeaseStatusEnum.active)
    r1l = Lease(property_id=pr_.id, tenant_id=rosa.id, status=LeaseStatusEnum.active)
    d.add_all([q2, r1l]); d.commit()
    def legacy(prop, autor, nombre, lease_id=None, creado=datetime(2026, 6, 1, 12), cuenta=cuenta_d,
               scope=None):
        x = SharedDocument(property_id=prop if isinstance(prop, int) else prop.id, account_id=cuenta, category="otro", file_name=nombre,
                           uploaded_by_user_id=autor, source="web", lease_id=lease_id, scope=scope,
                           created_at=creado, stored_path=None)
        d.add(x); d.commit(); return x.id
    F = {
        "inq_mara": legacy(pm, mara.id, "mig-ine-mara.pdf", lease_id=m1.id),
        "own_nico": legacy(pm, OD, "mig-para-nico.pdf", lease_id=m2.id),
        "own_sin": legacy(pm, OD, "mig-sin-contrato.pdf"),
        "own_ambiguo": legacy(pm, OD, "mig-ambiguo.pdf", lease_id=m2.id, creado=datetime(2025, 6, 1, 12)),
        "own_sin_fechas": legacy(pq, OD, "mig-sin-fechas.pdf", lease_id=q2.id),
        "own_unico": legacy(pr_, OD, "mig-unico.pdf", lease_id=r1l.id),
        "inq_sin_lease": legacy(pr_, nico.id, "mig-inq-ajeno.pdf"),
        "cuenta_cruzada": legacy(pm, mara.id, "mig-cruzado.pdf", cuenta=d.get(User, OE).account_id),
        "lease_otra_casa": legacy(pm, OD, "mig-otra-casa.pdf", lease_id=r1l.id),
        "inq_quique": legacy(pq, quique.id, "mig-quique.pdf"),
        "ya_clasificado": legacy(pm, mara.id, "mig-ya.pdf", scope="privado_propietario"),
    }
    M1, M1B, M2, Q1, R1L, NICO, PR_ID = m1.id, m1b.id, m2.id, q1.id, r1l.id, nico.id, pr_.id
    aud0 = d.query(AuditLog).filter(AuditLog.action == "shared_document.alcance_d038").count()
    d.close()
    res1 = _m38._clasificar_documentos(SessionLocal)
    def alc(k):
        d = SessionLocal(); x = d.get(SharedDocument, F[k]); d.close(); return (x.scope, x.lease_id)
    check("inquilino -> su contrato MÁS RECIENTE en esa casa (renovación)", alc("inq_mara") == ("contrato", M1B))
    check("propietario -> el contrato activo al subir, si nadie más pudo estarlo",
          alc("own_nico") == ("contrato", M2))
    check("propietario sin contrato al subir -> privado", alc("own_sin") == ("privado_propietario", None))
    check("propietario con OTRO contrato posiblemente activo a la fecha -> privado (no se adivina)",
          alc("own_ambiguo") == ("privado_propietario", None))
    check("contrato anterior terminado SIN fecha -> no se puede decidir -> privado",
          alc("own_sin_fechas") == ("privado_propietario", None))
    check("casa con un solo contrato -> ese contrato", alc("own_unico") == ("contrato", R1L))
    check("inquilino sin contrato en esa casa -> privado", alc("inq_sin_lease") == ("privado_propietario", None))
    check("cuenta del documento distinta a la de la casa -> privado",
          alc("cuenta_cruzada") == ("privado_propietario", None))
    check("lease_id de otra casa -> privado", alc("lease_otra_casa") == ("privado_propietario", None))
    check("inquilino con contrato terminado sin fechas -> ese contrato", alc("inq_quique") == ("contrato", Q1))
    check("una fila ya clasificada no se toca", alc("ya_clasificado") == ("privado_propietario", None))
    check("conteo de la primera corrida", res1 == {"contrato": 4, "privado_propietario": 6}, f"({res1})")
    antes_todo = {k: alc(k) for k in F}
    res2 = _m38._clasificar_documentos(SessionLocal)
    check("segunda corrida: no toca nada (idempotente)",
          res2 == {"contrato": 0, "privado_propietario": 0} and {k: alc(k) for k in F} == antes_todo)
    d = SessionLocal()
    aud = d.query(AuditLog).filter(AuditLog.action == "shared_document.alcance_d038").count()
    nico_ve = {x.id for x in scoped_shared_documents(d, d.get(User, NICO)).all()}
    d.close()
    check("la clasificación queda en la bitácora una vez (la segunda corrida no anota)", aud == aud0 + 1)
    check("tras migrar, Nico ve lo ligado a su contrato y no lo de Mara ni lo ambiguo",
          F["own_nico"] in nico_ve and F["inq_mara"] not in nico_ve and F["own_ambiguo"] not in nico_ve
          and F["own_sin"] not in nico_ve)
    # Al arrancar: una fila sin alcance se clasifica sola, y la columna se añade a una tabla vieja.
    d = SessionLocal(); nueva = legacy(PR_ID, OD, "mig-al-arrancar.pdf", lease_id=R1L); d.close()
    with TestClient(app):
        pass
    d = SessionLocal(); x = d.get(SharedDocument, nueva); d.close()
    check("al arrancar la app se clasifican las filas pendientes", (x.scope, x.lease_id) == ("contrato", R1L))
    import sqlite3
    from sqlalchemy import create_engine
    vieja = os.path.join(TMP, "vieja.db")
    con = sqlite3.connect(vieja)
    con.execute("CREATE TABLE shared_documents (id INTEGER PRIMARY KEY, property_id INTEGER NOT NULL, "
                "lease_id INTEGER, account_id INTEGER, uploaded_by_user_id INTEGER NOT NULL)")
    con.commit(); con.close()
    eng = create_engine(f"sqlite:///{vieja}")
    _m38._ensure_columnas_d038(eng); _m38._ensure_columnas_d038(eng)
    with eng.connect() as conn:
        from sqlalchemy import text as _t
        cols = [r[1] for r in conn.execute(_t("PRAGMA table_info(shared_documents)"))]
    eng.dispose()
    check("_ensure_columnas_d038 añade `scope` a una tabla vieja, una sola vez", cols.count("scope") == 1)

    print("\n== 24. D-038: la conservación respeta el alcance ==")
    d = SessionLocal()
    for lid in (M2,):
        l = d.get(Lease, lid); l.status = LeaseStatusEnum.ended; l.end_date = _d(2015, 1, 31)
    q = d.get(Lease, Q1)
    d.commit()
    sd = lambda k: d.get(SharedDocument, F[k])
    check("ligado a contrato terminado con fecha: vence a los 5 años",
          _c38.vencimiento_documento(d, sd("own_nico")) == _d(2020, 1, 31))
    check("privado del propietario: nunca vence", _c38.vencimiento_documento(d, sd("own_sin")) is None
          and _c38.vencimiento_documento(d, sd("own_ambiguo")) is None)
    check("contrato terminado sin terminated_at ni end_date: nunca vence (D-038)",
          q.terminated_at is None and q.end_date is None
          and _c38.vencimiento_documento(d, sd("inq_quique")) is None)
    sin_alc = SharedDocument(property_id=d.get(SharedDocument, F["own_nico"]).property_id, account_id=cuenta_d,
                             category="otro", file_name="sin-alcance.pdf", uploaded_by_user_id=NICO,
                             source="web", lease_id=M2, scope=None,
                             created_at=datetime(2014, 1, 1))
    check("sin clasificar (scope NULL): nunca vence", _c38.vencimiento_documento(d, sin_alc) is None)
    d.close()
    # Con bytes reales: el privado sobrevive a la purga; el del contrato, no.
    d = SessionLocal()
    pp = d.get(Property, PD2)
    ld = Lease(property_id=PD2, tenant_id=BETO, status=LeaseStatusEnum.active); d.add(ld); d.commit()
    doc_c = servicio.guardar(d, user=d.get(User, OD), prop=pp, categoria="otro", datos=PDF,
                             nombre="purga-contrato.pdf", lease=ld)
    doc_p = servicio.guardar(d, user=d.get(User, OD), prop=pp, categoria="otro", datos=PDF,
                             nombre="purga-privado.pdf")
    ld.status = LeaseStatusEnum.ended; ld.end_date = _d(2015, 1, 31); d.commit()
    DC, DP = doc_c.id, doc_p.id
    d.close()
    d = SessionLocal(); _c38.purgar_vencidos(d, hoy=_d(2099, 1, 1)); d.close()
    check("purga: el del contrato vencido pierde los bytes (fila conservada)",
          doc13(DC).withdrawn_reason == "conservación vencida (D-037)" and not en_disco13(DC))
    check("purga: el privado del propietario en la misma casa sigue intacto",
          doc13(DP).withdrawn_at is None and en_disco13(DP))

    print("\n== 25. Tope por expediente (CEO, 2026-12-09) ==")
    import threading as _th25
    tope_real = servicio.MAX_POR_EXPEDIENTE
    d = SessionLocal()
    cuenta25 = d.get(User, OD).account_id
    def u25(n, e):
        u = User(name=n, email=e, password_hash=hash_password("Pass123456!"), role=RoleEnum.tenant,
                 account_id=cuenta25)
        d.add(u); d.commit(); return u.id
    T1, T2, T3 = u25("Uno Topes", "t1top@example.com"), u25("Dos Topes", "t2top@example.com"), \
        u25("Tres Viejo", "t3top@example.com")
    casa25 = Property(owner_id=OD, account_id=cuenta25, title="Casa Topes"); d.add(casa25); d.commit()
    CASA = casa25.id
    l_old = Lease(property_id=CASA, tenant_id=T3, status=LeaseStatusEnum.ended, end_date=_d(2024, 1, 1))
    d.add(l_old); d.commit()
    l1 = Lease(property_id=CASA, tenant_id=T1, status=LeaseStatusEnum.active)
    l2 = Lease(property_id=CASA, tenant_id=T2, status=LeaseStatusEnum.active)
    d.add_all([l1, l2]); d.commit()
    L_OLD, L1_, L2_ = l_old.id, l1.id, l2.id
    # Lo ajeno, lleno: 3 del inquilino anterior (filas de antes, ya clasificadas).
    for i in range(3):
        d.add(SharedDocument(property_id=CASA, account_id=cuenta25, category="otro",
                             file_name=f"viejo-{i}.pdf", uploaded_by_user_id=T3, source="web",
                             lease_id=L_OLD, scope="contrato",
                             created_at=datetime(2023, 1, 1), stored_path=None))
    d.commit(); d.close()
    def g(uid, nombre, lease_id=None):
        d = SessionLocal()
        try:
            servicio.guardar(d, user=d.get(User, uid), prop=d.get(Property, CASA), categoria="otro",
                             datos=PDF, nombre=nombre, lease=d.get(Lease, lease_id) if lease_id else None)
            return "ok"
        except _HTTPExc as exc:
            return f"{exc.status_code}:{exc.detail}"
        finally:
            d.close()
    def cuenta_exp(lid):
        d = SessionLocal(); n = servicio.activos_en_expediente(d, CASA, lid); d.close(); return n
    servicio.MAX_POR_EXPEDIENTE = 3
    privados = [g(OD, f"priv-{i}.pdf") for i in range(3)]
    check("tope bajo (3): lo privado de la casa se llena con 3", privados == ["ok"] * 3)
    r_priv = g(OD, "priv-de-mas.pdf")
    check("privado: el 4.º se rechaza con su propio mensaje «Solo para mí»",
          r_priv.startswith("400:") and "Solo para mí" in r_priv)
    # Escenario de QA (M1): el inquilino sube hasta el rechazo. Con el tope por
    # casa lo habrían rechazado de inmediato (ya hay 6 ajenos) y, contando
    # cuántos le caben, deducía cuántos no ve. Ahora le caben exactamente 3,
    # los mismos que en una casa vacía.
    res1 = [g(T1, f"t1-{i}.pdf") for i in range(5)]
    check("M1: con 6 documentos ajenos en la casa, al inquilino le caben exactamente 3",
          res1[:3] == ["ok"] * 3 and all(x != "ok" for x in res1[3:]), f"({res1})")
    check("M1: el rechazo no menciona la casa ni otros conteos (solo SU expediente)",
          res1[3] == "400:" + servicio._mensaje_tope("tenant", L1_)
          and "casa" not in res1[3] and "Tu expediente" in res1[3])
    res2 = [g(T2, f"t2-{i}.pdf") for i in range(4)]
    check("dos contratos de la misma casa: el segundo tiene su propio tope (3, aunque el otro esté lleno)",
          res2[:3] == ["ok"] * 3 and res2[3] != "ok", f"({res2})")
    check("y los conteos quedan separados",
          (cuenta_exp(L1_), cuenta_exp(L2_), cuenta_exp(L_OLD), cuenta_exp(None)) == (3, 3, 3, 3))
    r_own = g(OD, "para-uno.pdf", L1_)
    check("el propietario tampoco pasa del tope de ese contrato (mensaje del contrato)",
          r_own.startswith("400:") and "este contrato" in r_own)
    # Retirados no cuentan (igual que antes) y liberan solo SU expediente.
    d = SessionLocal()
    priv0 = d.query(SharedDocument).filter(SharedDocument.file_name == "priv-0.pdf").first()
    servicio.retirar(d, doc=priv0, user=d.get(User, OD), motivo="sobra"); d.close()
    check("retirar un privado no le da lugar al inquilino", g(T1, "t1-tras-retiro-priv.pdf") != "ok")
    check("pero sí a lo privado", g(OD, "priv-nuevo.pdf") == "ok")
    d = SessionLocal()
    t10 = d.query(SharedDocument).filter(SharedDocument.file_name == "t1-0.pdf").first()
    servicio.retirar(d, doc=t10, user=d.get(User, T1), motivo="sobra"); d.close()
    check("retirar uno de su contrato le libera lugar", g(T1, "t1-tras-retiro.pdf") == "ok")
    # Carrera en un contrato: el segundo conteo, dentro de la transacción, decide.
    conteo_real = servicio.activos_en_expediente
    servicio.activos_en_expediente = lambda db, pid, lid: 0
    antes = n_docs()
    r = g(T2, "carrera-contrato.pdf")
    servicio.activos_en_expediente = conteo_real
    check("carrera (contrato): pasado el aviso temprano, el conteo en transacción rechaza",
          r.startswith("400:") and n_docs() == antes)
    servicio.MAX_POR_EXPEDIENTE = cuenta_exp(L2_) + 3
    res_h = []
    def hilo(i):
        res_h.append(g(T2, f"hilo-c-{i}.pdf"))
    hs = [_th25.Thread(target=hilo, args=(i,)) for i in range(8)]
    for h in hs: h.start()
    for h in hs: h.join()
    check("carrera (contrato): 8 subidas simultáneas con 3 lugares -> exactamente 3, sin pasar del tope",
          res_h.count("ok") == 3 and cuenta_exp(L2_) == servicio.MAX_POR_EXPEDIENTE,
          f"({res_h.count('ok')}, {cuenta_exp(L2_)})")
    check("y el contrato vecino no se movió", cuenta_exp(L1_) == 3)
    servicio.MAX_POR_EXPEDIENTE = tope_real

    print("\n== 21. Sin red ==")
    check("ninguna llamada a Meta en simulación",
          LLAMADAS_RED == {"enviar": 0, "descargar": 0}, f"({LLAMADAS_RED})")

print("\n==============================================")
print(f"RESULTADO: {ok} pasaron, {fail} fallaron")
sys.exit(1 if fail else 0)
