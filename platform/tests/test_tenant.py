"""Modulo de inquilinos + candados de modo simulacion. Base desechable."""
import os, sys, io, re, tempfile
import pathlib

TMP = tempfile.mkdtemp(prefix="aura_ten_")
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(TMP,'t.db')}"
os.environ["UPLOAD_DIR"] = os.path.join(TMP, "uploads")
os.environ["APP_ENV"] = "dev"
os.environ["DATA_MODE"] = "mock"
os.environ["TENANT_MODULE_ENABLED"] = "true"
# Base desechable (no es platform-mock.db): la purga de conservacion solo
# corre al arrancar si se pide explicitamente (N2 de QA).
os.environ["CONSERVACION_PURGA_ACTIVA"] = "true"
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient
from fastapi import HTTPException
from PIL import Image
from app.main import app
from app.db import SessionLocal
from app.auth import hash_password
from app.models import (User, Property, Lease, RoleEnum, LeaseStatusEnum,
                        MaintenanceTicket, TicketPhoto, TicketEvent)

ok = fail = 0
def check(name, cond, extra=""):
    global ok, fail
    if cond: ok += 1; print(f"  PASS  {name}")
    else: fail += 1; print(f"  FAIL  {name} {extra}")

def tok(client, url="/login"):
    r = client.get(url)
    m = re.search(r'name="csrf_token" value="([^"]+)"', r.text)
    return m.group(1) if m else None

def jpeg_bytes(w=2400, h=1800, exif_gps=True):
    img = Image.new("RGB", (w, h), (120, 90, 60))
    buf = io.BytesIO()
    if exif_gps:
        from PIL import Image as I
        exif = I.Exif()
        exif[0x8825] = {1: "N", 2: (21.0, 9.0, 0.0), 3: "W", 4: (86.0, 51.0, 0.0)}
        img.save(buf, format="JPEG", exif=exif)
    else:
        img.save(buf, format="JPEG")
    return buf.getvalue()

with TestClient(app) as c:
    db = SessionLocal()
    def mk(name, email, role):
        u = User(name=name, email=email, password_hash=hash_password("Pass123456!"), role=role)
        db.add(u); db.commit(); db.refresh(u); return u
    owner = mk("Owner A", "owner@example.com", RoleEnum.owner)
    ten   = mk("Inquilino A", "ten@example.com", RoleEnum.tenant)
    ten2  = mk("Inquilino B", "ten2@example.com", RoleEnum.tenant)
    prop = Property(owner_id=owner.id, title="Casa A"); db.add(prop); db.commit(); db.refresh(prop)
    lease = Lease(property_id=prop.id, tenant_id=ten.id, status=LeaseStatusEnum.active)
    db.add(lease); db.commit()
    # IDs como enteros simples: los objetos ORM quedan inutilizables al cerrar la sesion
    PROP_ID, TEN_ID, TEN2_ID, OWNER_ID = prop.id, ten.id, ten2.id, owner.id
    db.close()

    print("== 1. Candados de modo simulacion ==")
    from app.mockmode import validate_mock_email, validate_mock_phone, is_mock
    check("is_mock activo", is_mock())
    try:
        validate_mock_email("persona.real@gmail.com"); check("rechaza correo real", False, "(permitido!)")
    except HTTPException as e: check("rechaza correo real -> 400", e.status_code == 400)
    try:
        validate_mock_email("prueba@example.com"); check("acepta dominio de prueba", True)
    except HTTPException: check("acepta dominio de prueba", False)
    try:
        validate_mock_phone("+44 7700 900123"); check("rechaza telefono real", False, "(permitido!)")
    except HTTPException as e: check("rechaza telefono real -> 400", e.status_code == 400)
    try:
        validate_mock_phone("+52 555 0100 0000"); check("acepta telefono reservado", True)
    except HTTPException: check("acepta telefono reservado", False)

    print("\n== 2. Base separada (candado principal) ==")
    from app.db import _resolve_database_url, MOCK_DB_PATH, DEFAULT_DB_PATH
    os.environ.pop("DATABASE_URL")
    os.environ["DATA_MODE"] = "mock"
    check("modo mock -> platform-mock.db", "platform-mock.db" in _resolve_database_url())
    os.environ["DATA_MODE"] = "live"
    check("modo live -> platform.db", _resolve_database_url().endswith("platform.db"))
    os.environ["DATA_MODE"] = "mock"
    os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(TMP,'t.db')}"

    print("\n== 3. Candado legal ==")
    from app.mockmode import require_legal_clearance_for_live
    os.environ["DATA_MODE"] = "live"; os.environ.pop("LEGAL_CLEARANCE_REF", None)
    try:
        require_legal_clearance_for_live(); check("live sin Legal -> bloquea arranque", False, "(arranco!)")
    except RuntimeError: check("live sin referencia de Legal NO arranca", True)
    os.environ["LEGAL_CLEARANCE_REF"] = "LEGAL-2026-001"
    try:
        require_legal_clearance_for_live(); check("live con referencia si arranca", True)
    except RuntimeError: check("live con referencia si arranca", False)
    os.environ["DATA_MODE"] = "mock"; os.environ.pop("LEGAL_CLEARANCE_REF")

    print("\n== 4. Sesion de inquilino ==")
    t = tok(c)
    r = c.post("/login", data={"email": "ten@example.com", "password": "Pass123456!",
                               "csrf_token": t}, follow_redirects=False)
    check("inquilino inicia sesion", r.status_code == 302, f"(fue {r.status_code})")
    r = c.get("/inquilino")
    check("panel de inquilino carga", r.status_code == 200, f"(fue {r.status_code})")
    check("banda MODO PRUEBAS visible", "MODO PRUEBAS" in r.text)
    check("WhatsApp desactivado en pruebas", "desactivado" in r.text or "wa.me" not in r.text)

    print("\n== 5. Crear ticket con foto ==")
    t = tok(c, "/inquilino/tickets/nuevo")
    check("formulario manual disponible sin llave AI", t is not None)
    r = c.post("/inquilino/tickets/nuevo",
               data={"title": "Gotea el lavabo", "description": "Desde ayer",
                     "category": "plomeria", "priority": "media",
                     "location_in_unit": "Bano", "csrf_token": t},
               files=[("photos", ("foto.jpg", jpeg_bytes(), "image/jpeg"))],
               follow_redirects=False)
    check("ticket creado -> 302", r.status_code == 302, f"(fue {r.status_code})")
    db = SessionLocal()
    tk = db.query(MaintenanceTicket).first()
    check("ticket guardado", tk is not None)
    check("public_ref generada", bool(tk and tk.public_ref), f"({tk.public_ref if tk else None})")
    check("property_id del servidor, no del formulario", tk.property_id == PROP_ID)
    ph = db.query(TicketPhoto).filter(TicketPhoto.ticket_id == tk.id).first()
    check("foto guardada", ph is not None)
    check("foto redimensionada a <=1568px", ph and max(ph.width, ph.height) <= 1568,
          f"({ph.width}x{ph.height})" if ph else "")
    check("EXIF marcado como eliminado", ph and ph.exif_stripped)
    # verificacion real del EXIF en disco
    from app.uploads import resolve_stored_path
    with Image.open(resolve_stored_path(ph.stored_path)) as im:
        gps = (im.getexif() or {}).get(0x8825)
    check("GPS del EXIF realmente eliminado", not gps, f"(gps={gps})")
    ev = db.query(TicketEvent).filter(TicketEvent.ticket_id == tk.id).count()
    check("historial registrado", ev >= 1)
    TK_ID, PH_ID = tk.id, ph.id
    db.close()

    print("\n== 6. Emergencia detectada del lado del servidor ==")
    t = tok(c, "/inquilino/tickets/nuevo")
    c.post("/inquilino/tickets/nuevo",
           data={"title": "Huele a gas en la cocina", "description": "fuerte olor",
                 "category": "otro", "priority": "baja", "csrf_token": t},
           follow_redirects=False)
    db = SessionLocal()
    tk2 = db.query(MaintenanceTicket).filter(MaintenanceTicket.title.like("%gas%")).first()
    check("prioridad elevada a emergencia pese a elegir 'baja'",
          tk2 and tk2.priority.value == "emergencia", f"({tk2.priority.value if tk2 else None})")
    db.close()

    print("\n== 7. Fotos protegidas (no publicas) ==")
    r = c.get(f"/media/tickets/{TK_ID}/{PH_ID}")
    check("autor ve su foto", r.status_code == 200, f"(fue {r.status_code})")
    anon = TestClient(app)
    r = anon.get(f"/media/tickets/{TK_ID}/{PH_ID}")
    check("sin sesion -> 401", r.status_code == 401, f"(fue {r.status_code})")
    c2 = TestClient(app)
    t2 = tok(c2)
    c2.post("/login", data={"email": "ten2@example.com", "password": "Pass123456!",
                            "csrf_token": t2}, follow_redirects=False)
    r = c2.get(f"/media/tickets/{TK_ID}/{PH_ID}")
    check("otro inquilino -> 404", r.status_code == 404, f"(fue {r.status_code})")
    r = c2.get(f"/inquilino/tickets/{TK_ID}")
    check("otro inquilino no ve el ticket -> 404", r.status_code == 404, f"(fue {r.status_code})")

    print("\n== 8. Archivos maliciosos ==")
    t = tok(c, "/inquilino/tickets/nuevo")
    r = c.post("/inquilino/tickets/nuevo",
               data={"title": "Prueba", "csrf_token": t},
               files=[("photos", ("shell.jpg", b"<?php system($_GET['c']); ?>", "image/jpeg"))],
               follow_redirects=False)
    check("PHP disfrazado de .jpg rechazado -> 400", r.status_code == 400, f"(fue {r.status_code})")

    print("\n== 9. Agente AI degrada sin llave ==")
    from app import ai_agent
    check("is_configured() False sin llave", not ai_agent.is_configured())
    try:
        ai_agent.draft_ticket([{"role": "user", "content": "hola"}])
        check("draft_ticket lanza AgentUnavailable", False, "(no lanzo)")
    except ai_agent.AgentUnavailable:
        check("draft_ticket lanza AgentUnavailable (no rompe)", True)
    check("red de emergencia funciona sin AI",
          ai_agent.apply_emergency_safety_net("hay humo", {})["is_emergency"] is True)

    print("\n== 10. Bandera del modulo ==")
    os.environ["TENANT_MODULE_ENABLED"] = "false"
    r = c.get("/inquilino")
    check("modulo apagado -> 503", r.status_code == 503, f"(fue {r.status_code})")
    os.environ["TENANT_MODULE_ENABLED"] = "true"

    print("\n== 11. Conservacion de fotos de tickets: 5 anios (D-037) ==")
    from datetime import date, datetime as _dt
    from app import conservacion, uploads
    from app.models import AuditLog, TicketStatusEnum
    def foto_en_disco(pid):
        d = SessionLocal(); x = d.get(TicketPhoto, pid); d.close()
        return os.path.exists(uploads.resolve_stored_path(x.stored_path))
    def fila(pid):
        d = SessionLocal(); x = d.get(TicketPhoto, pid); d.expunge_all(); d.close(); return x
    def purgar(hoy):
        d = SessionLocal(); r = conservacion.purgar_vencidos(d, hoy=hoy); d.close(); return r
    LEJOS = date(2099, 1, 1)
    check("foto del ticket en disco y visible para su autor",
          foto_en_disco(PH_ID) and c.get(f"/media/tickets/{TK_ID}/{PH_ID}").status_code == 200)
    r = purgar(LEJOS)
    check("ticket ABIERTO: nunca se purga, ni en 2099", r.fotos == 0 and foto_en_disco(PH_ID))
    db = SessionLocal()
    tk = db.get(MaintenanceTicket, TK_ID)
    tk.status = TicketStatusEnum.resolved; tk.resolved_at = _dt(2020, 1, 1)
    # B3: cada foto cumple ademas sus 5 anios desde la subida; esta se subio
    # al reportar, antes del cierre.
    db.get(TicketPhoto, PH_ID).created_at = _dt(2019, 12, 1)
    db.commit(); db.close()
    r = purgar(LEJOS)
    check("ticket cerrado pero contrato VIGENTE: no se purga", r.fotos == 0 and foto_en_disco(PH_ID))
    db = SessionLocal()
    ls = db.query(Lease).filter(Lease.tenant_id == TEN_ID).first()
    ls.status = LeaseStatusEnum.ended; ls.end_date = None; db.commit(); db.close()
    r = purgar(LEJOS)
    check("contrato terminado SIN fecha de fin: no dispara nada", r.fotos == 0 and foto_en_disco(PH_ID))
    db = SessionLocal()
    ls = db.query(Lease).filter(Lease.tenant_id == TEN_ID).first()
    ls.end_date = date(2021, 3, 1); db.commit(); db.close()
    r = purgar(date(2026, 2, 28))
    check("un dia antes de los 5 anios: no se purga", r.fotos == 0 and foto_en_disco(PH_ID))
    r = purgar(date(2026, 3, 1))
    x = fila(PH_ID)
    check("a los 5 anios del fin del contrato: se borran los bytes",
          r.fotos == 1 and not foto_en_disco(PH_ID))
    check("la fila se conserva, marcada con fecha y motivo",
          x is not None and x.purged_at is not None
          and x.purged_reason == "conservación vencida (D-037)")
    check("la foto purgada ya no se sirve -> 404",
          c.get(f"/media/tickets/{TK_ID}/{PH_ID}").status_code == 404)
    check("ni aparece en la ficha del ticket",
          f"/media/tickets/{TK_ID}/{PH_ID}" not in c.get(f"/inquilino/tickets/{TK_ID}").text)
    check("aislamiento intacto: otro inquilino sigue en 404",
          c2.get(f"/inquilino/tickets/{TK_ID}").status_code == 404
          and c2.get(f"/media/tickets/{TK_ID}/{PH_ID}").status_code == 404)
    db = SessionLocal()
    aud = db.query(AuditLog).filter(AuditLog.action == "conservacion.purga",
                                    AuditLog.object_type == "ticket_photo",
                                    AuditLog.object_id == PH_ID).count()
    db.close()
    check("queda en la bitacora", aud == 1)
    r = purgar(date(2030, 1, 1))
    check("idempotente: la segunda vez no toca nada", r.fotos == 0 and not r.errores)
    # Ticket sin inquilino (lo levanto el propietario): 5 anios desde el cierre.
    db = SessionLocal()
    tko = MaintenanceTicket(property_id=PROP_ID, reported_by_user_id=OWNER_ID, title="Revision anual",
                            status=TicketStatusEnum.resolved, resolved_at=_dt(2020, 6, 15, 10, 0))
    tka = MaintenanceTicket(property_id=PROP_ID, reported_by_user_id=OWNER_ID, title="Sigue abierto",
                            status=TicketStatusEnum.open)
    db.add_all([tko, tka]); db.commit()
    fo = TicketPhoto(ticket_id=tko.id, phase="closing",
                     **uploads.save_ticket_photo_bytes(jpeg_bytes(400, 300), tko.id, OWNER_ID))
    fa = TicketPhoto(ticket_id=tka.id,
                     **uploads.save_ticket_photo_bytes(jpeg_bytes(400, 300), tka.id, OWNER_ID))
    fo.created_at = _dt(2020, 6, 1); fa.created_at = _dt(2009, 12, 1)
    db.add_all([fo, fa]); db.commit(); FO, FA, TKA = fo.id, fa.id, tka.id; db.close()
    r = purgar(date(2025, 6, 14))
    check("ticket del propietario: antes de 5 anios del cierre no se purga",
          r.fotos == 0 and foto_en_disco(FO))
    r = purgar(date(2025, 6, 15))
    check("ticket del propietario: a los 5 anios del cierre se purga (fila conservada)",
          r.fotos == 1 and not foto_en_disco(FO) and fila(FO).purged_at is not None)
    check("el ticket abierto del propietario no se toca",
          foto_en_disco(FA) and fila(FA).purged_at is None)
    # En el arranque, con la fecha real, y sin que una falla lo tumbe.
    db = SessionLocal()
    tka = db.get(MaintenanceTicket, TKA)
    tka.status = TicketStatusEnum.resolved; tka.resolved_at = _dt(2010, 1, 1); db.commit(); db.close()
    with TestClient(app):
        pass
    check("al arrancar la app se purga lo vencido",
          not foto_en_disco(FA) and fila(FA).purged_at is not None)
    real = conservacion.purgar_vencidos
    def _revienta(*a, **k): raise RuntimeError("purga rota")
    conservacion.purgar_vencidos = _revienta
    try:
        with TestClient(app) as c3:
            arranco = c3.get("/api/health").status_code == 200
    except Exception:
        arranco = False
    conservacion.purgar_vencidos = real
    check("una falla de la purga no tumba el arranque", arranco)
    check("sumar 5 anios a un 29 de febrero cae en 28",
          conservacion.sumar_anios(date(2024, 2, 29), 5) == date(2029, 2, 28))

    print("\n== 12. Correcciones de QA a la conservacion (D-037) ==")
    from datetime import timezone as _tz, timedelta as _td
    # B3: foto subida DESPUES del cierre de un ticket ya vencido.
    db = SessionLocal()
    tko = db.get(MaintenanceTicket, db.get(TicketPhoto, FO).ticket_id)
    nueva = TicketPhoto(ticket_id=tko.id, phase="closing",
                        **uploads.save_ticket_photo_bytes(jpeg_bytes(400, 300), tko.id, OWNER_ID))
    db.add(nueva); db.commit(); NUEVA = nueva.id
    subida = db.get(TicketPhoto, NUEVA).created_at.date(); db.close()
    aniv = conservacion.sumar_anios(subida, 5)
    r = purgar(aniv - _td(days=1))
    check("B3: foto subida tras el cierre de un ticket vencido NO se purga antes de 5 anios de su subida",
          foto_en_disco(NUEVA) and fila(NUEVA).purged_at is None, f"({r.fotos}, {r.errores})")
    r = purgar(aniv)
    check("B3: a los 5 anios de su propia subida, si",
          not foto_en_disco(NUEVA) and fila(NUEVA).purged_at is not None)
    check("B3: vencimiento_foto = el mas tardio de los dos; sin fecha de subida, nunca",
          conservacion.vencimiento_foto(TicketPhoto(created_at=_dt(2010, 1, 1)), date(2020, 1, 1))
          == date(2020, 1, 1)
          and conservacion.vencimiento_foto(TicketPhoto(created_at=_dt(2019, 5, 5)), date(2020, 1, 1))
          == date(2024, 5, 5)
          and conservacion.vencimiento_foto(TicketPhoto(created_at=None), date(2020, 1, 1)) is None
          and conservacion.vencimiento_foto(TicketPhoto(created_at=_dt(2010, 1, 1)), None) is None)

    # M2 (fotos): si el archivo no se puede borrar, la fila NO se marca y se reintenta.
    db = SessionLocal()
    tkm = MaintenanceTicket(property_id=PROP_ID, reported_by_user_id=OWNER_ID, title="Bloqueada",
                            status=TicketStatusEnum.resolved, resolved_at=_dt(2012, 1, 1))
    db.add(tkm); db.commit()
    fm = TicketPhoto(ticket_id=tkm.id,
                     **uploads.save_ticket_photo_bytes(jpeg_bytes(400, 300), tkm.id, OWNER_ID))
    fm.created_at = _dt(2011, 12, 1)
    db.add(fm); db.commit(); FM = fm.id; db.close()
    _remove_real = os.remove
    def _bloqueado(ruta, *a, **k):
        raise PermissionError("archivo bloqueado")
    os.remove = _bloqueado
    try:
        r = purgar(LEJOS)
    finally:
        os.remove = _remove_real
    check("M2 foto: borrado fallido -> la fila NO se marca, el archivo sigue y se anota el error",
          foto_en_disco(FM) and fila(FM).purged_at is None
          and any(f"ticket_photo {FM}" in e for e in r.errores), f"({r.errores})")
    r = purgar(LEJOS)
    check("M2 foto: la siguiente corrida lo reintenta y ahora si",
          not foto_en_disco(FM) and fila(FM).purged_at is not None and not r.errores)

    # B2 (tickets): el contrato de referencia es de OTRA casa -> no dispara.
    db = SessionLocal()
    prop2 = Property(owner_id=OWNER_ID, title="Casa Otra"); db.add(prop2); db.commit()
    l2 = Lease(property_id=prop2.id, tenant_id=TEN2_ID, status=LeaseStatusEnum.ended,
               end_date=date(2010, 1, 1))
    db.add(l2); db.commit()
    tkb = MaintenanceTicket(property_id=PROP_ID, reported_by_user_id=TEN2_ID, title="Cruzado",
                            lease_id=l2.id, status=TicketStatusEnum.resolved,
                            resolved_at=_dt(2010, 6, 1))
    db.add(tkb); db.commit()
    fb = TicketPhoto(ticket_id=tkb.id,
                     **uploads.save_ticket_photo_bytes(jpeg_bytes(400, 300), tkb.id, TEN2_ID))
    fb.created_at = _dt(2009, 12, 1)
    db.add(fb); db.commit(); FB, TKB = fb.id, tkb.id
    check("B2 ticket: vencimiento None con contrato de otra casa",
          conservacion.vencimiento_ticket(db, db.get(MaintenanceTicket, TKB)) is None)
    db.close()
    r = purgar(LEJOS)
    check("B2 ticket: contrato de referencia de OTRA casa -> la foto no se purga",
          foto_en_disco(FB) and fila(FB).purged_at is None)

    # Renovaciones (CEO, ajuste 2026-12-08) en fotos de tickets del inquilino.
    db = SessionLocal()
    tkr = MaintenanceTicket(property_id=PROP_ID, reported_by_user_id=TEN_ID, title="Antes de renovar",
                            status=TicketStatusEnum.resolved, resolved_at=_dt(2020, 2, 1))
    db.add(tkr); db.commit(); TKR = tkr.id
    check("renovacion (tickets): sin renovar, vence a 5 anios del contrato original",
          conservacion.vencimiento_ticket(db, db.get(MaintenanceTicket, TKR)) == date(2026, 3, 1))
    ren = Lease(property_id=PROP_ID, tenant_id=TEN_ID, status=LeaseStatusEnum.active)
    db.add(ren); db.commit(); REN = ren.id
    check("renovacion (tickets): contrato renovado VIGENTE -> no vence",
          conservacion.vencimiento_ticket(db, db.get(MaintenanceTicket, TKR)) is None)
    ren = db.get(Lease, REN); ren.status = LeaseStatusEnum.ended; ren.end_date = date(2024, 1, 1)
    db.commit()
    check("renovacion (tickets): renovacion terminada -> cuenta su fin",
          conservacion.vencimiento_ticket(db, db.get(MaintenanceTicket, TKR)) == date(2029, 1, 1))
    db.close()

    # M3 / decision del CEO: interruptor CONSERVACION_PURGA_ACTIVA.
    def _con_env(**vals):
        viejos = {k: os.environ.get(k) for k in vals}
        for k, v in vals.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v
        return viejos
    viejos = _con_env(CONSERVACION_PURGA_ACTIVA=None, DATA_MODE="live")
    live_sin_var = conservacion.purga_activa()
    os.environ["CONSERVACION_PURGA_ACTIVA"] = "true"; live_true = conservacion.purga_activa()
    os.environ["DATA_MODE"] = "mock"; os.environ.pop("CONSERVACION_PURGA_ACTIVA")
    # N2: cuenta la base que se abre de verdad, no solo DATA_MODE. Solo se
    # calculan rutas: ninguna de estas bases se abre.
    from app import db as _appdb
    URL_MOCK = f"sqlite:///{_appdb.MOCK_DB_PATH}"
    URL_REAL = f"sqlite:///{_appdb.DEFAULT_DB_PATH}"
    mock_sin_var = conservacion.purga_activa(URL_MOCK)
    real_sin_var = conservacion.purga_activa(URL_REAL)
    otra_sin_var = conservacion.purga_activa()  # la base desechable de esta prueba
    os.environ["CONSERVACION_PURGA_ACTIVA"] = "false"; mock_false = conservacion.purga_activa(URL_MOCK)
    os.environ["CONSERVACION_PURGA_ACTIVA"] = "true"
    real_true = conservacion.purga_activa(URL_REAL)
    otra_true = conservacion.purga_activa()
    _con_env(**viejos)
    check("interruptor: con datos reales y sin variable -> APAGADA", live_sin_var is False)
    check("interruptor: con datos reales y =true -> encendida", live_true is True)
    check("interruptor: en simulacion con platform-mock.db sin variable -> encendida; =false -> apagada",
          mock_sin_var is True and mock_false is False)
    check("N2: DATA_MODE=mock apuntando a platform.db -> nunca purga, ni con =true",
          real_sin_var is False and real_true is False
          and conservacion.base_real(URL_REAL) and not conservacion.base_de_simulacion(URL_REAL))
    check("N2: DATA_MODE=mock con otra base (no la de simulacion) -> como live: solo con =true",
          otra_sin_var is False and otra_true is True
          and not conservacion.base_de_simulacion() and not conservacion.base_real())
    db = SessionLocal()
    tks = MaintenanceTicket(property_id=PROP_ID, reported_by_user_id=OWNER_ID, title="Seco",
                            status=TicketStatusEnum.resolved, resolved_at=_dt(2012, 1, 1))
    db.add(tks); db.commit()
    fs = TicketPhoto(ticket_id=tks.id,
                     **uploads.save_ticket_photo_bytes(jpeg_bytes(400, 300), tks.id, OWNER_ID))
    fs.created_at = _dt(2011, 12, 1)
    db.add(fs); db.commit(); FS = fs.id; db.close()
    viejos = _con_env(CONSERVACION_PURGA_ACTIVA="false")
    try:
        db = SessionLocal(); r = conservacion.al_arrancar(db); db.close()
        check("apagada: conteo en seco, no borra bytes ni marca filas",
              r.en_seco and r.fotos >= 1 and foto_en_disco(FS) and fila(FS).purged_at is None,
              f"({r})")
        db = SessionLocal()
        cont = (db.query(AuditLog).filter(AuditLog.action == "conservacion.conteo")
                .order_by(AuditLog.id.desc()).first())
        purgas = db.query(AuditLog).filter(AuditLog.action == "conservacion.purga",
                                           AuditLog.object_id == FS).count()
        db.close()
        check("apagada: el conteo queda en la bitacora, sin constancia de purga",
              cont is not None and f"fotos={r.fotos}" in (cont.meta or "") and purgas == 0)
        with TestClient(app):
            pass
        check("apagada: el arranque tampoco borra", foto_en_disco(FS) and fila(FS).purged_at is None)
        # Idempotencia del ensayo `migrate --simular`: mismo conteo -> ninguna fila nueva.
        def n_conteos():
            d_ = SessionLocal()
            n_ = d_.query(AuditLog).filter(AuditLog.action == "conservacion.conteo").count()
            d_.close(); return n_
        n0 = n_conteos()
        db = SessionLocal(); conservacion.al_arrancar(db); db.close()
        db = SessionLocal(); conservacion.al_arrancar(db); db.close()
        with TestClient(app):
            pass
        check("conteo en seco: arranques seguidos con el mismo estado no escriben otra fila",
              n_conteos() == n0, f"({n0} -> {n_conteos()})")
        db = SessionLocal()
        tks2 = MaintenanceTicket(property_id=PROP_ID, reported_by_user_id=OWNER_ID, title="Seco 2",
                                 status=TicketStatusEnum.resolved, resolved_at=_dt(2012, 1, 1))
        db.add(tks2); db.commit()
        fs2 = TicketPhoto(ticket_id=tks2.id,
                          **uploads.save_ticket_photo_bytes(jpeg_bytes(400, 300), tks2.id, OWNER_ID))
        fs2.created_at = _dt(2011, 12, 1)
        db.add(fs2); db.commit(); db.close()
        db = SessionLocal(); r2 = conservacion.al_arrancar(db); db.close()
        db = SessionLocal()
        cont2 = (db.query(AuditLog).filter(AuditLog.action == "conservacion.conteo")
                 .order_by(AuditLog.id.desc()).first())
        db.close()
        check("conteo en seco: si cambia el conteo, escribe UNA fila nueva con los números nuevos",
              n_conteos() == n0 + 1 and r2.fotos == r.fotos + 1
              and f"fotos={r2.fotos}" in (cont2.meta or ""), f"({n0} -> {n_conteos()}, {r2})")
        db = SessionLocal(); conservacion.al_arrancar(db); db.close()
        check("conteo en seco: y con ese nuevo estado tampoco repite", n_conteos() == n0 + 1)
    finally:
        _con_env(**viejos)
    viejos = _con_env(CONSERVACION_PURGA_ACTIVA="true")
    try:
        db = SessionLocal(); r = conservacion.al_arrancar(db); db.close()
    finally:
        _con_env(**viejos)
    check("encendida: purga como siempre",
          not r.en_seco and r.fotos >= 1 and not foto_en_disco(FS) and fila(FS).purged_at is not None)

    # B1: hoy en Cancun, no en UTC; y la fecha limite.
    check("B1: 02:30 UTC del 9 de dic. es todavia el 8 en Cancun",
          conservacion._hoy(_dt(2026, 12, 9, 2, 30)) == date(2026, 12, 8))
    check("B1: 05:00 UTC del 9 de dic. ya es el 9 en Cancun",
          conservacion._hoy(_dt(2026, 12, 9, 5, 0)) == date(2026, 12, 9))
    check("B1: tambien con fecha con zona", conservacion._hoy(
        _dt(2026, 12, 9, 4, 59, tzinfo=_tz.utc)) == date(2026, 12, 8))
    check("B1: limite: se conserva hasta el dia anterior al aniversario inclusive",
          not conservacion.puede_purgarse(date(2026, 2, 28), date(2026, 3, 1))
          and conservacion.puede_purgarse(date(2026, 3, 1), date(2026, 3, 1))
          and conservacion.puede_purgarse(date(2026, 3, 2), date(2026, 3, 1))
          and not conservacion.puede_purgarse(date(2099, 1, 1), None))

print(f"\n{'='*46}\nRESULTADO: {ok} pasaron, {fail} fallaron")
sys.exit(1 if fail else 0)
