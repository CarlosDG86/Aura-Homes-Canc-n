"""Conservación de 5 años desde que termina el contrato (D-037).

Aplica a los **documentos del expediente compartido** y a las **fotos de los
tickets**. Pasado el plazo se borran **los bytes** y se conserva **la fila**,
marcada con la fecha y el motivo «conservación vencida (D-037)»: nada que
sirva de registro se borra, y así se puede responder «aquí hubo una foto y se
borró tal día por conservación», que es distinto de «nunca hubo nada».

## Qué fecha cuenta (criterio; lo marcado SUPUESTO lo confirma el CEO)

Un contrato solo dispara el plazo si está **terminado** (`status = ended`)
**y tiene alguna fecha de fin**. Aún vigente, o sin ninguna fecha: nada se
borra.

**Desde qué fecha cuentan los 5 años (CEO, ajuste del 2026-12-08):** la
**más tardía** entre la fecha de fin pactada (`Lease.end_date`) y la fecha
real de término (`Lease.terminated_at`, que registra «Terminar»). Si solo
existe una, esa. Todo el criterio vive en una sola función,
`fin_de_contrato`.

**Renovaciones (CEO, ajuste 2026-12-08): sí reinician el plazo.** Lo de un
inquilino en una casa cuenta desde el fin de su contrato más reciente en esa
casa; si tiene alguno vigente ahí, nada suyo se purga
(`fin_del_inquilino_en_casa`). Los contratos en otra casa no cuentan.

El contrato de referencia tiene que ser **de la misma casa y la misma
cuenta** que el documento o el ticket; si no (un dato corrupto o importado),
no dispara nada.

**Qué día se purga.** «Hoy» es la fecha de Cancún (`America/Cancun`, UTC−5
fijo, sin horario de verano desde 2015), no la de UTC. `vence` es el
aniversario (fin + 5 años) y es el **primer día en que se puede purgar**: se
conserva hasta el día anterior inclusive. Ver `puede_purgarse`.

Documentos compartidos (alcance de D-038):
- **Ligado a un contrato** (`scope = "contrato"`, lo haya subido el
  inquilino o el propietario): 5 años desde el fin del contrato más reciente
  del inquilino de ESE contrato en esa casa (renovaciones incluidas, con las
  reglas de arriba).
- **Privado del propietario** (`scope = "privado_propietario"`): **nunca se
  purga automáticamente**. No hay contrato del que contar.
- Sin clasificar (`scope` NULL) o con un contrato que no cuadra: nada.
- **Contratos terminados sin `terminated_at` ni `end_date`** (los anteriores a
  la columna): nunca disparan la purga. D-038: no se rellena esa fecha desde
  la bitácora; si un día se quiere purgarlos, el propietario la captura.

Fotos de tickets (todas las del ticket, de cualquier fase):
- Un ticket **abierto nunca** se purga.
- Reportado por un **inquilino**: 5 años desde el fin de su contrato más
  reciente en esa casa, renovaciones incluidas (SUPUESTO en cuanto a fotos).
- Sin inquilino ni contrato (lo creó el propietario): 5 años desde el
  **cierre** del ticket (`resolved_at`) (SUPUESTO).
- Y además, **cada foto** se conserva al menos 5 años desde su propia subida
  (`created_at`): una foto añadida a un ticket ya cerrado y vencido no se
  borra en el siguiente arranque. El vencimiento de una foto es el más
  tardío de los dos.

**No toca comprobantes fiscales** (`documents`): su conservación es D-026, que
sigue abierta.

## Cuándo corre

Al arrancar (`main.on_startup` → `al_arrancar`), junto a la purga de
WhatsApp. **Con datos reales está APAGADA por omisión** (decisión del CEO,
2026-12-08) hasta que el abogado confirme los 5 años: solo hace un conteo en
seco. Ver `purga_activa` y `CONSERVACION_PURGA_ACTIVA` en `.env.example`. Es idempotente
(lo ya purgado no se vuelve a tocar) y nunca lanza: una falla se registra y el
arranque sigue. Cada borrado queda en la bitácora (`audit`, acción
`conservacion.purga`).
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from .models import (Lease, LeaseStatusEnum, MaintenanceTicket, Property, SharedDocument,
                     TicketPhoto, TicketStatusEnum, User)

log = logging.getLogger("aura.conservacion")

PLAZO_ANIOS = 5
MOTIVO = "conservación vencida (D-037)"


def _zona_cancun():
    """`America/Cancun`. Sin la base de zonas (Windows sin `tzdata`), UTC−5 fijo.

    Cancún está en UTC−5 todo el año desde el 2015-02-01 (sin horario de
    verano), así que el respaldo da la misma fecha. No se añade `tzdata` como
    dependencia solo por esto.
    """
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("America/Cancun")
    except Exception:  # noqa: BLE001 — ZoneInfoNotFoundError, o sin zoneinfo
        return timezone(timedelta(hours=-5), "America/Cancun")


ZONA = _zona_cancun()


def _ahora() -> datetime:
    """Marca de tiempo para las filas: UTC sin zona, como el resto de la app."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _hoy(ahora_utc: Optional[datetime] = None) -> date:
    """La fecha de HOY en Cancún. `ahora_utc` (con o sin zona) solo para pruebas."""
    ahora = ahora_utc or datetime.now(timezone.utc)
    if ahora.tzinfo is None:
        ahora = ahora.replace(tzinfo=timezone.utc)
    return ahora.astimezone(ZONA).date()


def puede_purgarse(hoy: date, vence: Optional[date]) -> bool:
    """`True` si `hoy` ya es (o pasó) el primer día de purga.

    `vence` es el aniversario: se conserva hasta `vence - 1 día` inclusive y
    se purga desde `vence`. `None` significa «nunca, hoy».
    """
    return vence is not None and hoy >= vence


def _fecha(valor) -> Optional[date]:
    if valor is None:
        return None
    return valor.date() if isinstance(valor, datetime) else valor


def sumar_anios(d: date, anios: int) -> date:
    """`d` más `anios` años. Un 29 de febrero cae en 28 si el destino no es bisiesto."""
    try:
        return d.replace(year=d.year + anios)
    except ValueError:
        return d.replace(year=d.year + anios, day=28)


def _rol(user) -> Optional[str]:
    rol = getattr(user, "role", None)
    return getattr(rol, "value", rol)


def fin_de_contrato(lease: Optional[Lease]) -> Optional[date]:
    """Desde qué fecha cuentan los 5 años de un contrato, o `None` si no dispara.

    ÚNICO lugar donde se decide qué fecha de fin cuenta. Decisión del CEO
    (D-037, ajuste 2026-12-08): la **más tardía** entre la fecha de fin
    pactada (`end_date`) y la fecha real de término (`terminated_at`, que
    registra «Terminar»). Si solo existe una, esa. Un contrato que no está
    terminado no dispara nada, aunque su fecha pactada ya haya pasado (el
    inquilino que se queda de mes a mes).

    `terminated_at` se guarda en UTC; cuenta su fecha en Cancún.
    """
    if lease is None or lease.status != LeaseStatusEnum.ended:
        return None
    fechas = [f for f in (_fecha(lease.end_date),
                          _hoy(lease.terminated_at) if lease.terminated_at else None)
              if f is not None]
    return max(fechas) if fechas else None


def _cuenta_de_casa(db, property_id: Optional[int]) -> Optional[int]:
    prop = db.get(Property, property_id) if property_id else None
    return prop.account_id if prop is not None else None


def _contrato_de_la_casa(db, lease: Optional[Lease], property_id: int,
                         account_id: Optional[int]) -> Optional[Lease]:
    """`lease` solo si es de ESA casa y de ESA cuenta; si no, `None` (B2).

    Por las rutas de la aplicación no puede llegar otro contrato, pero un dato
    corrupto o importado sí, y un borrado irreversible no se fía de eso.
    """
    if lease is None or lease.property_id != property_id:
        return None
    if account_id is not None and _cuenta_de_casa(db, lease.property_id) != account_id:
        return None
    return lease


def fin_del_inquilino_en_casa(db, tenant_id: Optional[int], property_id: int,
                              account_id: Optional[int]) -> Optional[date]:
    """Fin que cuenta para TODO lo de un inquilino en una casa (renovaciones).

    Decisión del CEO (ajuste 2026-12-08): una renovación reinicia el plazo.
    Se miran todos los contratos de ese inquilino en ESA casa y ESA cuenta
    (los de otra casa no cuentan):
    - si alguno sigue vigente (o terminó sin ninguna fecha), nada se purga;
    - si no, cuenta el fin más tardío entre ellos (el de su contrato más
      reciente), con `fin_de_contrato` para cada uno.
    """
    if tenant_id is None:
        return None
    contratos = [l for l in (db.query(Lease)
                             .filter(Lease.tenant_id == tenant_id,
                                     Lease.property_id == property_id).all())
                 if _contrato_de_la_casa(db, l, property_id, account_id) is not None]
    if not contratos:
        return None
    fines = [fin_de_contrato(l) for l in contratos]
    if any(f is None for f in fines):
        return None
    return max(fines)


def vencimiento_documento(db, doc: SharedDocument) -> Optional[date]:
    """Primer día en que se purga un documento compartido, o `None` si nunca (hoy)."""
    cuenta = _cuenta_de_casa(db, doc.property_id)
    if doc.account_id is not None and doc.account_id != cuenta:
        return None  # el documento no cuadra con la cuenta de su casa: no se toca
    # D-038: el alcance decide, no quién lo subió. Solo lo ligado a un
    # contrato tiene un plazo; lo privado del propietario y lo que aún no se
    # clasificó no se purgan nunca de forma automática.
    if doc.scope != "contrato" or not doc.lease_id:
        return None
    lease = _contrato_de_la_casa(db, db.get(Lease, doc.lease_id), doc.property_id, cuenta)
    if lease is None:
        return None
    # El plazo del inquilino de ESE contrato en esa casa, renovaciones incluidas.
    fin = fin_del_inquilino_en_casa(db, lease.tenant_id, doc.property_id, cuenta)
    return sumar_anios(fin, PLAZO_ANIOS) if fin else None


def vencimiento_ticket(db, ticket: MaintenanceTicket) -> Optional[date]:
    """Primer día en que se purgan las fotos de un ticket, o `None` si nunca (hoy).

    Es el plazo del TICKET; cada foto además respeta el suyo
    (`vencimiento_foto`).
    """
    if ticket.status != TicketStatusEnum.resolved:
        return None  # un ticket abierto nunca se purga
    autor = db.get(User, ticket.reported_by_user_id)
    if _rol(autor) == "tenant":
        fin = fin_del_inquilino_en_casa(db, autor.id, ticket.property_id,
                                        _cuenta_de_casa(db, ticket.property_id))
        return sumar_anios(fin, PLAZO_ANIOS) if fin else None
    # Sin inquilino que reportara: desde el cierre del ticket.
    if ticket.resolved_at is None:
        return None
    return sumar_anios(ticket.resolved_at.date(), PLAZO_ANIOS)


def vencimiento_foto(foto: TicketPhoto, vence_ticket: Optional[date]) -> Optional[date]:
    """El más tardío entre el plazo del ticket y 5 años desde la subida de la foto (B3).

    Sin fecha de subida no se puede demostrar el plazo: no se purga.
    """
    subida = _fecha(foto.created_at)
    if vence_ticket is None or subida is None:
        return None
    return max(vence_ticket, sumar_anios(subida, PLAZO_ANIOS))


VARIABLE_INTERRUPTOR = "CONSERVACION_PURGA_ACTIVA"


def _ruta_de_base(url: Optional[str] = None) -> Optional[str]:
    """Ruta absoluta del archivo SQLite que se abre de verdad, o `None`."""
    from sqlalchemy.engine import make_url

    from . import db as _db

    try:
        base = make_url(url or _db.DATABASE_URL).database
    except Exception:  # noqa: BLE001
        return None
    if not base or base == ":memory:":
        return None
    return os.path.normcase(os.path.abspath(base))


def _es_ruta(ruta: Optional[str], otra: str) -> bool:
    return ruta is not None and ruta == os.path.normcase(os.path.abspath(otra))


def base_de_simulacion(url: Optional[str] = None) -> bool:
    """¿La base que se abre es `platform-mock.db`? (no basta `DATA_MODE=mock`)."""
    from . import db as _db

    return _es_ruta(_ruta_de_base(url), _db.MOCK_DB_PATH)


def base_real(url: Optional[str] = None) -> bool:
    """¿La base que se abre es `platform.db`, la de los datos reales?"""
    from . import db as _db

    return _es_ruta(_ruta_de_base(url), _db.DEFAULT_DB_PATH)


def purga_activa(url: Optional[str] = None) -> bool:
    """¿Se borra de verdad al arrancar? (D-037, ajuste del CEO 2026-12-08).

    Con datos reales (`DATA_MODE=live`):
    - apagada salvo `CONSERVACION_PURGA_ACTIVA` en `1`/`true`/`yes`/`si`, que
      se pone solo cuando el abogado confirme los 5 años.

    En simulación (`DATA_MODE=mock`) importa **qué base se abre de verdad**
    (N2 de QA: un `DATABASE_URL` explícito gana sobre `DATA_MODE`):
    - `platform-mock.db`: encendida por omisión, para poder probarla; la
      variable puede apagarla.
    - `platform.db` (configuración prohibida, pero posible): **nunca** purga,
      ni con la variable. Con `UPLOAD_DIR` de simulación los archivos «no
      estarían» y se marcarían filas reales como purgadas.
    - cualquier otra ruta (las bases desechables de las pruebas): como en
      `live`, apagada salvo la variable.

    Apagada, el arranque solo hace un conteo en seco (`purgar_vencidos(...,
    en_seco=True)`): cuenta, registra y no toca nada.
    """
    from .mockmode import is_mock

    valor = (os.environ.get(VARIABLE_INTERRUPTOR) or "").strip().lower()
    explicita = valor in {"1", "true", "yes", "si", "sí"}
    if not is_mock():
        return explicita
    if base_real(url):
        return False
    if base_de_simulacion(url):
        return explicita if valor else True
    return explicita


@dataclass
class Resultado:
    documentos: int = 0
    fotos: int = 0
    errores: list = field(default_factory=list)
    #: `True` si fue un conteo en seco: los números son lo que SE PURGARÍA.
    en_seco: bool = False


def _borrar_foto(stored_path: str) -> None:
    """Borra la foto. Lanza si sigue en disco: la fila no se marca y se reintenta."""
    from . import uploads

    ruta = uploads.resolve_stored_path(stored_path)
    try:
        os.remove(ruta)
    except FileNotFoundError:
        pass  # ya no estaba: la fila se marca igual
    if os.path.exists(ruta):
        raise OSError("la foto sigue en disco")


def purgar_vencidos(db, hoy: Optional[date] = None, en_seco: bool = False) -> Resultado:
    """Borra los bytes de lo que pasó su plazo y marca las filas. Nunca lanza.

    `en_seco=True`: el mismo recorrido, pero solo cuenta lo que purgaría; no
    borra ningún archivo ni toca ninguna fila.
    """
    from . import docstore
    from .security import audit

    hoy = hoy or _hoy()
    res = Resultado(en_seco=en_seco)
    try:
        # --- Documentos del expediente compartido ---
        docs = (db.query(SharedDocument)
                .filter(SharedDocument.withdrawn_at.is_(None)).all())
        for doc in docs:
            try:
                vence = vencimiento_documento(db, doc)
                if not puede_purgarse(hoy, vence):
                    continue
                if en_seco:
                    res.documentos += 1
                    continue
                # M2: la fila solo se marca si el archivo YA NO está en disco.
                # Si sigue (bloqueado, sin permiso), se anota el error y el
                # siguiente arranque lo reintenta: la fila sigue sin retirar.
                if doc.stored_path and not docstore.borrar_bytes(doc.stored_path):
                    res.errores.append(f"shared_document {doc.id}: el archivo sigue en disco")
                    log.warning("Conservación D-037: no se pudo borrar el archivo del "
                                "documento %s; se reintenta en el siguiente arranque", doc.id)
                    continue
                doc.withdrawn_at = _ahora()
                doc.withdrawn_by_user_id = None
                doc.withdrawn_reason = MOTIVO
                db.commit()
                res.documentos += 1
                audit(db, None, "conservacion.purga", actor=None, object_type="shared_document",
                      object_id=doc.id, meta=f"property={doc.property_id} vence={vence.isoformat()}")
            except Exception as exc:  # noqa: BLE001 — una fila rara no frena a las demás
                db.rollback()
                res.errores.append(f"shared_document {doc.id}: {type(exc).__name__}")

        # --- Fotos de tickets cerrados ---
        tickets = (db.query(MaintenanceTicket)
                   .filter(MaintenanceTicket.status == TicketStatusEnum.resolved).all())
        for ticket in tickets:
            try:
                vence_ticket = vencimiento_ticket(db, ticket)
                if not puede_purgarse(hoy, vence_ticket):
                    continue
                fotos = (db.query(TicketPhoto)
                         .filter(TicketPhoto.ticket_id == ticket.id,
                                 TicketPhoto.purged_at.is_(None)).all())
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                res.errores.append(f"ticket {ticket.id}: {type(exc).__name__}")
                continue
            for foto in fotos:
                try:
                    vence = vencimiento_foto(foto, vence_ticket)
                    if not puede_purgarse(hoy, vence):
                        continue  # B3: la foto aún no cumple sus propios 5 años
                    if en_seco:
                        res.fotos += 1
                        continue
                    _borrar_foto(foto.stored_path)
                    foto.purged_at = _ahora()
                    foto.purged_reason = MOTIVO
                    db.commit()
                    res.fotos += 1
                    audit(db, None, "conservacion.purga", actor=None, object_type="ticket_photo",
                          object_id=foto.id,
                          meta=f"ticket={ticket.id} vence={vence.isoformat()}")
                except Exception as exc:  # noqa: BLE001 — se reintenta en el siguiente arranque
                    db.rollback()
                    res.errores.append(f"ticket_photo {foto.id}: {type(exc).__name__}")
    except Exception as exc:  # noqa: BLE001 — limpieza: nunca tumba el arranque
        log.exception("Purga de conservación (D-037) fallida")
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        res.errores.append(type(exc).__name__)
    if res.errores:
        log.warning("Purga de conservación (D-037) con %d errores: %s",
                    len(res.errores), "; ".join(res.errores[:10]))
    return res


def al_arrancar(db, hoy: Optional[date] = None) -> Resultado:
    """Lo que corre en cada arranque: purga si está activa; si no, conteo en seco.

    El conteo en seco queda en el log en cada arranque y en la bitácora
    (`conservacion.conteo`, con los números) **solo cuando cambia** respecto al
    último conteo registrado: así dos arranques sobre el mismo estado no
    cambian la base y el ensayo `migrate --simular` puede exigir idempotencia.
    """
    from .security import audit

    activa = purga_activa()
    res = purgar_vencidos(db, hoy=hoy, en_seco=not activa)
    if not activa:
        log.warning("Conservación D-037 APAGADA (%s): no se borra nada. Se purgarían %d "
                    "documentos y %d fotos.", VARIABLE_INTERRUPTOR, res.documentos, res.fotos)
        try:
            meta = (f"en_seco documentos={res.documentos} fotos={res.fotos} "
                    f"errores={len(res.errores)}")
            # Solo si cambió respecto al último conteo registrado: con los
            # mismos números, otra fila no dice nada nuevo y haría que dos
            # arranques seguidos sobre el mismo estado cambien la base (el
            # ensayo `migrate --simular` lo marcaría, con razón, como no
            # idempotente). El log del proceso sí sale en cada arranque.
            from .models import AuditLog

            ultimo = (db.query(AuditLog.meta)
                      .filter(AuditLog.action == "conservacion.conteo")
                      .order_by(AuditLog.id.desc()).first())
            if ultimo is None or ultimo[0] != meta:
                audit(db, None, "conservacion.conteo", actor=None, object_type="conservacion",
                      meta=meta)
        except Exception:  # noqa: BLE001 — nunca tumba el arranque
            log.exception("No se pudo registrar el conteo en seco de conservación")
    return res
