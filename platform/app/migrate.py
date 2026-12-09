"""Migración de la etapa E9: cuentas como raíz de aislamiento (D-013).

No hay Alembic en este proyecto. El esquema se aplica al arrancar, con
`create_all()` para las tablas nuevas y funciones idempotentes que hacen
`PRAGMA table_info` + `ALTER TABLE ADD COLUMN` para las columnas. Este módulo
sigue ese patrón y añade lo único que el resto no hace: **escribir filas**.

## Dónde se llama, y por qué importa tanto

`migrar()` se invoca desde `main.py`, en el `on_startup`, **justo después de
las tres `_ensure_*` y antes del bloque de siembra**. No es una preferencia de
estilo: el bloque de siembra hace `if existing_admin: return` y sale de
`on_startup()`. La base real del CEO tiene un administrador, así que cualquier
cosa registrada después de esa línea **nunca correría allí** — y, peor, sí
correría sobre una base nueva y vacía, así que las pruebas locales pasarían y
solo la base del CEO quedaría sin migrar.

## Qué hace el relleno, en una sola transacción

1. Crea la cuenta operadora de Aura y le asigna todos los administradores.
2. Crea una cuenta por cada propietario que no tenga.
3. Marca como **operadora** toda cuenta con alguna propiedad publicada en el
   sitio (`site_ref IS NOT NULL`). Sin esto, la siguiente sincronización
   dejaría de publicar las casas que ya están en el sitio.
4. Copia la cuenta del dueño a cada propiedad.
5. Asigna a cada inquilino la cuenta del dueño de su arrendamiento activo. Si
   hay cero o más de un candidato, lo deja en NULL y lo reporta.

Las cuentas migradas nacen con `plan_assigned_at = NULL` («plan sin asignar»)
y sin reloj de prueba: nadie hereda una prueba ya empezada, y ninguna queda
por encima de su límite el primer día (D-020).
"""
from __future__ import annotations

import os
from typing import Optional

from sqlalchemy import text

from . import plans

#: Versión de esquema que deja esta migración. Sin esto, una base a medio
#: migrar y una recién creada son indistinguibles.
SCHEMA_VERSION = "C1"
SCHEMA_VERSION_KEY = "schema_version"

#: Nombre de la cuenta operadora. `docs/decisions/DECISION_LOG.md` D-011 sigue
#: abierta (¿«Enterprise» o «Business» Solutions?); se usa el que hoy aparece
#: en CLAUDE.md y se renombra con un UPDATE cuando el CEO decida.
CUENTA_OPERADORA = "Aura Enterprise Solutions"


# --- DDL ---------------------------------------------------------------------


def _ensure_account_columns(engine) -> None:
    """`properties.account_id`. (`users.account_id` la añade `main.py`.)"""
    if not engine.url.get_backend_name().startswith("sqlite"):
        return
    with engine.begin() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(properties)"))}
        if not cols:
            return  # la tabla no existe todavía; create_all se encarga
        if "account_id" not in cols:
            conn.execute(text("ALTER TABLE properties ADD COLUMN account_id INTEGER"))


def _ensure_login_attempt_kind(engine) -> None:
    """`login_attempts.kind` (E10).

    Va acompañada **en el mismo commit** del filtro `kind IS NULL` en
    `security.ip_is_rate_limited`. Sin esa línea, las solicitudes de
    recuperación cuentan como fallos de acceso y once peticiones a
    `/recuperar` dejan sin `/login` a toda una IP compartida durante un
    minuto: una negación de servicio trivial contra una oficina.
    """
    if not engine.url.get_backend_name().startswith("sqlite"):
        return
    with engine.begin() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(login_attempts)"))}
        if not cols:
            return
        if "kind" not in cols:
            conn.execute(text("ALTER TABLE login_attempts ADD COLUMN kind VARCHAR"))


def _ensure_columnas_e12(engine) -> None:
    """Columnas de E12: proveedores, fase de la foto y comprobantes.

    `ticket_photos.phase` entra **NOT NULL con DEFAULT constante**, que SQLite
    sí admite en `ADD COLUMN` — el propio repo lo hace con `users.is_active`.
    Eso ahorra el UPDATE de relleno: las fotos que ya existen son todas del
    inquilino al reportar, que es justo el valor por omisión.
    """
    if not engine.url.get_backend_name().startswith("sqlite"):
        return

    porTabla = {
        "maintenance_tickets": {
            "provider_id": "ALTER TABLE maintenance_tickets ADD COLUMN provider_id INTEGER",
        },
        "ticket_photos": {
            "phase": "ALTER TABLE ticket_photos ADD COLUMN phase VARCHAR NOT NULL DEFAULT 'report'",
        },
        "documents": {
            "ticket_id": "ALTER TABLE documents ADD COLUMN ticket_id INTEGER",
            "account_id": "ALTER TABLE documents ADD COLUMN account_id INTEGER",
            "expense_id": "ALTER TABLE documents ADD COLUMN expense_id INTEGER",
            "provider_id": "ALTER TABLE documents ADD COLUMN provider_id INTEGER",
            "stored_path": "ALTER TABLE documents ADD COLUMN stored_path VARCHAR",
            "content_type": "ALTER TABLE documents ADD COLUMN content_type VARCHAR",
            "bytes": "ALTER TABLE documents ADD COLUMN bytes INTEGER",
            "sha256": "ALTER TABLE documents ADD COLUMN sha256 VARCHAR",
            "uploaded_by_user_id": "ALTER TABLE documents ADD COLUMN uploaded_by_user_id INTEGER",
            "doc_date": "ALTER TABLE documents ADD COLUMN doc_date DATE",
            "fiscal_year": "ALTER TABLE documents ADD COLUMN fiscal_year INTEGER",
            "deleted_at": "ALTER TABLE documents ADD COLUMN deleted_at DATETIME",
        },
        "properties": {
            # E13. NULL hereda de la cuenta; no hay UPDATE masivo a propósito.
            "tax_jurisdiction": "ALTER TABLE properties ADD COLUMN tax_jurisdiction VARCHAR",
        },
        "expenses": {
            # Quién paga (CEO, 2026-11-05). NOT NULL con DEFAULT constante,
            # que SQLite sí admite en ADD COLUMN: lo ya capturado lo pagó el
            # propietario, que es el valor por omisión, así que no hace falta
            # ningún UPDATE de relleno.
            "paid_by": "ALTER TABLE expenses ADD COLUMN paid_by VARCHAR(10) NOT NULL DEFAULT 'owner'",
        },
        "ai_usage": {
            # El tope de gasto del agente es hoy mensual y GLOBAL: con varias
            # cuentas, la primera que use cotización automática dejaría sin
            # presupuesto a todas las demás. Esta columna es el requisito para
            # que el tope pase a ser por cuenta; la fórmula es de otra área.
            "account_id": "ALTER TABLE ai_usage ADD COLUMN account_id INTEGER",
        },
    }

    with engine.begin() as conn:
        for tabla, columnas in porTabla.items():
            cols = {r[1] for r in conn.execute(text(f"PRAGMA table_info({tabla})"))}
            if not cols:
                continue  # la tabla no existe todavía; create_all se encarga
            for nombre, ddl in columnas.items():
                if nombre not in cols:
                    conn.execute(text(ddl))


def _ensure_columnas_d037(engine) -> None:
    """Columnas de D-037: aviso de privacidad y conservación de fotos.

    - `whatsapp_links.privacy_notice_shown_at`: cuándo vio el aviso corto.
      NULL en los vínculos que ya existían, que es justo lo que hace que el
      bot se lo muestre la primera vez que les pida fotos.
    - `ticket_photos.purged_at` / `purged_reason`: la foto cuyos bytes se
      borraron por conservación vencida conserva su fila.
    - `leases.terminated_at`: cuándo se terminó DE VERDAD el contrato (al
      pulsar «Terminar»), distinta de la fecha de fin pactada (`end_date`).
      Los contratos que ya estaban terminados quedan en NULL: no se inventa
      una fecha que nadie registró.

    Todas nullable y sin relleno: idempotente como las demás.
    """
    if not engine.url.get_backend_name().startswith("sqlite"):
        return
    porTabla = {
        "whatsapp_links": {
            "privacy_notice_shown_at":
                "ALTER TABLE whatsapp_links ADD COLUMN privacy_notice_shown_at DATETIME",
        },
        "ticket_photos": {
            "purged_at": "ALTER TABLE ticket_photos ADD COLUMN purged_at DATETIME",
            "purged_reason": "ALTER TABLE ticket_photos ADD COLUMN purged_reason VARCHAR(120)",
        },
        "leases": {
            "terminated_at": "ALTER TABLE leases ADD COLUMN terminated_at DATETIME",
        },
    }
    with engine.begin() as conn:
        for tabla, columnas in porTabla.items():
            cols = {r[1] for r in conn.execute(text(f"PRAGMA table_info({tabla})"))}
            if not cols:
                continue  # la tabla no existe todavía; create_all se encarga
            for nombre, ddl in columnas.items():
                if nombre not in cols:
                    conn.execute(text(ddl))


def _ensure_columnas_d038(engine) -> None:
    """`shared_documents.scope` (D-038): de qué contrato es o si es privado.

    Nullable y sin DEFAULT a propósito: un DEFAULT clasificaría de golpe todas
    las filas viejas sin mirarlas. NULL significa «sin clasificar» y se trata
    como privado (nadie más que el propietario lo ve) hasta que
    `_clasificar_documentos` decida, en este mismo arranque.
    `lease_id` ya existía (era la constancia del contrato vigente al subir).
    """
    if not engine.url.get_backend_name().startswith("sqlite"):
        return
    with engine.begin() as conn:
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(shared_documents)"))}
        if not cols:
            return  # la tabla no existe todavía; create_all se encarga
        if "scope" not in cols:
            conn.execute(text("ALTER TABLE shared_documents ADD COLUMN scope VARCHAR(20)"))


def _ensure_missing_indexes(engine) -> None:
    """Índices nuevos y deuda acumulada, todos con `IF NOT EXISTS`.

    Va después del DDL de columnas porque `ix_properties_account_id` depende de
    una columna que acaba de añadirse.

    Los índices UNIQUE se crean solo si los datos ya cumplen la restricción.
    En la base real, `properties.site_ref` **no tiene** el índice único que
    `models.py` declara, así que hoy nada impide dos propiedades apuntando a la
    misma ficha pública. Crearlo a ciegas sobre datos duplicados reventaría el
    arranque; comprobarlo antes convierte un fallo de arranque en un aviso.
    """
    if not engine.url.get_backend_name().startswith("sqlite"):
        return

    normales = {
        "ix_properties_account_id": "CREATE INDEX IF NOT EXISTS ix_properties_account_id ON properties (account_id)",
        "ix_users_account_id": "CREATE INDEX IF NOT EXISTS ix_users_account_id ON users (account_id)",
        "ix_leases_property_status": "CREATE INDEX IF NOT EXISTS ix_leases_property_status ON leases (property_id, status)",
        "ix_leases_tenant_status": "CREATE INDEX IF NOT EXISTS ix_leases_tenant_status ON leases (tenant_id, status)",
        "ix_maintenance_tickets_property_id": "CREATE INDEX IF NOT EXISTS ix_maintenance_tickets_property_id ON maintenance_tickets (property_id)",
        # E12. `create_all(checkfirst)` salta las tablas existentes y por tanto
        # no crea índices sobre columnas añadidas por ALTER: van a mano.
        "ix_tickets_provider": "CREATE INDEX IF NOT EXISTS ix_tickets_provider ON maintenance_tickets (provider_id)",
        "ix_ticket_photos_phase": "CREATE INDEX IF NOT EXISTS ix_ticket_photos_phase ON ticket_photos (ticket_id, phase)",
        "ix_documents_ticket": "CREATE INDEX IF NOT EXISTS ix_documents_ticket ON documents (ticket_id)",
        "ix_documents_account_year": "CREATE INDEX IF NOT EXISTS ix_documents_account_year ON documents (account_id, fiscal_year)",
        "ix_ai_usage_account": "CREATE INDEX IF NOT EXISTS ix_ai_usage_account ON ai_usage (account_id)",
        # D-038: el inquilino ve su expediente por `lease_id`.
        "ix_shared_documents_lease_id": "CREATE INDEX IF NOT EXISTS ix_shared_documents_lease_id ON shared_documents (lease_id)",
    }
    unicos = {
        "ix_properties_site_ref": ("properties", "site_ref"),
        "ix_maintenance_tickets_public_ref": ("maintenance_tickets", "public_ref"),
    }

    with engine.begin() as conn:
        existentes = {r[0] for r in conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table'"))}

        for nombre, ddl in normales.items():
            tabla = ddl.split(" ON ")[1].split(" ")[0]
            if tabla in existentes:
                try:
                    conn.execute(text(ddl))
                except Exception as exc:  # noqa: BLE001
                    print(f"  [migración] no se pudo crear {nombre}: {exc}")

        for nombre, (tabla, col) in unicos.items():
            if tabla not in existentes:
                continue
            cols = {r[1] for r in conn.execute(text(f"PRAGMA table_info({tabla})"))}
            if col not in cols:
                continue
            fila = conn.execute(text(
                f"SELECT COUNT({col}), COUNT(DISTINCT {col}) FROM {tabla}")).fetchone()
            if fila and fila[0] != fila[1]:
                print(f"  [migración] AVISO: {tabla}.{col} tiene valores repetidos "
                      f"({fila[0]} filas, {fila[1]} distintos). No se crea {nombre}; "
                      f"hay que resolver los duplicados a mano.")
                continue
            try:
                conn.execute(text(
                    f"CREATE UNIQUE INDEX IF NOT EXISTS {nombre} ON {tabla} ({col})"))
            except Exception as exc:  # noqa: BLE001
                print(f"  [migración] no se pudo crear {nombre}: {exc}")


# --- Versión de esquema ------------------------------------------------------


def _schema_version(db) -> Optional[str]:
    from .models import PlatformSetting

    fila = db.query(PlatformSetting).filter(
        PlatformSetting.key == SCHEMA_VERSION_KEY).first()
    return fila.value if fila else None


def _set_schema_version(db, valor: str) -> None:
    from .models import PlatformSetting

    fila = db.query(PlatformSetting).filter(
        PlatformSetting.key == SCHEMA_VERSION_KEY).first()
    if fila:
        fila.value = valor
    else:
        db.add(PlatformSetting(key=SCHEMA_VERSION_KEY, value=valor))


# --- Relleno de filas --------------------------------------------------------


def _nombre_base(engine) -> Optional[str]:
    ruta = engine.url.database
    return os.path.basename(ruta) if ruta else None


def _backfill_accounts(engine, SessionLocal) -> dict:
    """Crea las cuentas y reparte `account_id`. Idempotente.

    Todo en una transacción: si algo falla a media asignación, una propiedad
    podría quedar en una cuenta y su dueño en otra, que es exactamente la
    deriva que `PRAGMA foreign_keys = 0` no puede impedir.
    """
    from .models import Account, Lease, LeaseStatusEnum, Property, RoleEnum, User

    resumen = {"cuentas_creadas": 0, "usuarios_asignados": 0,
               "propiedades_asignadas": 0, "inquilinos_sin_cuenta": 0,
               "omitida": False}

    db = SessionLocal()
    try:
        if _schema_version(db) == SCHEMA_VERSION:
            resumen["omitida"] = True
            return resumen

        origen = _nombre_base(engine)

        # 1. Cuenta operadora de Aura, para los administradores.
        admins = db.query(User).filter(User.role == RoleEnum.admin).all()
        if admins:
            operadora = db.query(Account).filter(
                Account.name == CUENTA_OPERADORA).first()
            if operadora is None:
                operadora = Account(
                    name=CUENTA_OPERADORA, is_operator=True,
                    plan=plans.PLAN_ENTERPRISE_PLUS, status=plans.ESTADO_ACTIVA,
                    plan_assigned_at=None, trial_started_at=None,
                    created_in_db=origen,
                )
                db.add(operadora)
                db.flush()
                resumen["cuentas_creadas"] += 1
            for a in admins:
                if a.account_id is None:
                    a.account_id = operadora.id
                    resumen["usuarios_asignados"] += 1

        # 2. Una cuenta por propietario que no tenga.
        for duenio in db.query(User).filter(User.role == RoleEnum.owner,
                                            User.account_id.is_(None)).all():
            cuenta = Account(
                name=duenio.name or f"Propietario #{duenio.id}",
                plan=plans.PLAN_ENTERPRISE_PLUS,
                status=plans.ESTADO_ACTIVA,
                # «Plan sin asignar»: nadie ha decidido todavía su plan
                # comercial, y la ficha de administración lo pinta así.
                plan_assigned_at=None,
                # Nadie hereda un reloj de prueba ya empezado (D-020).
                trial_started_at=None, trial_ends_at=None,
                primary_user_id=duenio.id,
                created_in_db=origen,
            )
            db.add(cuenta)
            db.flush()
            duenio.account_id = cuenta.id
            resumen["cuentas_creadas"] += 1
            resumen["usuarios_asignados"] += 1

        # La sesión se abre con `autoflush=False` (db.py:45), así que las
        # asignaciones de arriba siguen pendientes y NO las ve ninguna
        # consulta. Sin este flush explícito, el paso 3 consultaba una foto
        # incompleta: solo veía a los propietarios cuya asignación había
        # volcado por casualidad el `flush()` de una iteración posterior, y el
        # último se quedaba fuera. En la base real eso dejaba una de las tres
        # casas publicadas en una cuenta no operadora, es decir, sin publicar
        # a la siguiente sincronización.
        db.flush()

        # 3. Operadora = tiene alguna propiedad publicada en el sitio.
        #    Sin esto, la sincronización dejaría de publicar las casas que ya
        #    están en el sitio público.
        cuentas_de_owner = [
            fila[0] for fila in db.query(User.account_id)
                                  .filter(User.role == RoleEnum.owner,
                                          User.account_id.isnot(None))
                                  .distinct().all()
        ]
        con_publicadas = {
            fila[0] for fila in db.query(User.account_id)
                                  .join(Property, Property.owner_id == User.id)
                                  .filter(User.account_id.isnot(None),
                                          Property.site_ref.isnot(None))
                                  .distinct().all()
        }
        for cuenta_id in cuentas_de_owner:
            if cuenta_id in con_publicadas:
                cuenta = db.get(Account, cuenta_id)
                if cuenta is not None and not cuenta.is_operator:
                    cuenta.is_operator = True

        # 4. Cada propiedad hereda la cuenta de su dueño.
        for prop in db.query(Property).filter(Property.account_id.is_(None)).all():
            duenio = db.get(User, prop.owner_id)
            if duenio is not None and duenio.account_id is not None:
                prop.account_id = duenio.account_id
                resumen["propiedades_asignadas"] += 1

        # Segundo flush obligatorio, por el mismo motivo que el anterior: el
        # paso 5 consulta `Property.account_id`, que el paso 4 acaba de dejar
        # pendiente. Sin esto, la consulta lee NULL y ningún inquilino recibe
        # cuenta.
        db.flush()

        # 5. Inquilinos: la cuenta del dueño de su arrendamiento activo.
        for inq in db.query(User).filter(User.role == RoleEnum.tenant,
                                         User.account_id.is_(None)).all():
            cuentas = {
                fila[0]
                for fila in db.query(Property.account_id)
                              .join(Lease, Lease.property_id == Property.id)
                              .filter(Lease.tenant_id == inq.id,
                                      Lease.status == LeaseStatusEnum.active,
                                      Property.account_id.isnot(None))
                              .distinct()
            }
            if len(cuentas) == 1:
                inq.account_id = cuentas.pop()
                resumen["usuarios_asignados"] += 1
            else:
                # Cero o varias: se deja NULL a propósito y se reporta. Adivinar
                # metería a una persona en la cuenta equivocada.
                resumen["inquilinos_sin_cuenta"] += 1

        _set_schema_version(db, SCHEMA_VERSION)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return resumen


def asegurar_cuenta_operadora(db, engine) -> Optional[int]:
    """Da cuenta operadora a los administradores que no tengan. Devuelve su id.

    Existe porque en una base **nueva** el orden juega en contra: `migrar()`
    corre antes que el bloque de siembra, así que cuando se rellenan las
    cuentas todavía no hay ningún administrador y el paso 1 no encuentra a
    quién asignar. Sin esta función, el administrador de una instalación
    recién creada se quedaría sin cuenta para siempre — y `migrar()` no lo
    arreglaría en el siguiente arranque, porque la versión de esquema ya
    estaría fijada y el relleno se salta.

    Idempotente: se puede llamar en cada arranque.
    """
    from .models import Account, RoleEnum, User

    admins = db.query(User).filter(User.role == RoleEnum.admin).all()
    if not admins:
        return None

    cuenta = db.query(Account).filter(Account.name == CUENTA_OPERADORA).first()
    if cuenta is None:
        cuenta = Account(
            name=CUENTA_OPERADORA, is_operator=True,
            plan=plans.PLAN_ENTERPRISE_PLUS, status=plans.ESTADO_ACTIVA,
            plan_assigned_at=None, trial_started_at=None,
            created_in_db=_nombre_base(engine),
        )
        db.add(cuenta)
        db.flush()

    cambios = False
    for a in admins:
        if a.account_id is None:
            a.account_id = cuenta.id
            cambios = True
    if cambios:
        db.commit()
    return cuenta.id


# --- D-038: alcance de los documentos que ya existían ----------------------


def _rol_de(user) -> Optional[str]:
    rol = getattr(user, "role", None)
    return getattr(rol, "value", rol)


def _pudo_estar_activo(lease, momento) -> bool:
    """¿Pudo `lease` estar activo en `momento`? Ante la duda, SÍ.

    Solo descarta lo que los datos prueban: empezó después (`start_date`) o
    terminó antes (`terminated_at`, que registra «Terminar»). La fecha pactada
    (`end_date`) no prueba nada: el inquilino pudo quedarse de mes a mes. Un
    contrato terminado sin `terminated_at` pudo estar activo en cualquier
    momento; D-038 prohíbe deducir esa fecha de la bitácora.
    """
    if momento is None:
        return True
    if lease.start_date is not None and lease.start_date > momento.date():
        return False
    if lease.terminated_at is not None and lease.terminated_at < momento:
        return False
    return True


def _alcance_de_fila(db, doc) -> tuple:
    """`(scope, lease_id)` para una fila anterior a D-038. Nunca inventa.

    - Subido por un **inquilino**: su contrato más reciente en esa casa (la
      casa fija la cuenta). Sin contrato ahí: privado.
    - Subido por el **propietario** (o un administrador): el contrato que
      estaba activo en esa casa cuando se subió. La evidencia es el
      `lease_id` que la plataforma escribió en ese momento (el arrendamiento
      activo más reciente de la casa). Se acepta solo si:
        * es de esa casa y los datos no lo contradicen (no empezó después ni
          terminó antes de la subida), y
        * ningún OTRO contrato de la casa pudo estar activo a la vez. Solo
          cuentan los de id menor: uno de id mayor activo entonces habría sido
          el elegido. Con dos posibles (cuartos rentados por separado, o un
          contrato terminado sin fecha registrada) no se puede decidir.
      Sin `lease_id` no había contrato activo al subir: privado.
    - Cualquier duda (casa inexistente, cuenta cruzada, autor desconocido):
      `privado_propietario`, lo más restrictivo.
    """
    from .models import Lease, Property, User

    privado = ("privado_propietario", None)
    prop = db.get(Property, doc.property_id)
    if prop is None:
        return privado
    if (doc.account_id is not None and prop.account_id is not None
            and doc.account_id != prop.account_id):
        return privado
    autor = db.get(User, doc.uploaded_by_user_id)
    if autor is None:
        return privado

    if _rol_de(autor) == "tenant":
        if (autor.account_id is not None and prop.account_id is not None
                and autor.account_id != prop.account_id):
            return privado
        lease = (db.query(Lease)
                 .filter(Lease.tenant_id == autor.id, Lease.property_id == prop.id)
                 .order_by(Lease.id.desc()).first())
        return ("contrato", lease.id) if lease is not None else privado

    if not doc.lease_id:
        return privado
    lease = db.get(Lease, doc.lease_id)
    if lease is None or lease.property_id != prop.id:
        return privado
    if not _pudo_estar_activo(lease, doc.created_at):
        return privado
    otros = (db.query(Lease)
             .filter(Lease.property_id == prop.id, Lease.id < lease.id).all())
    # Los de id menor ya existían al subir (los ids solo crecen). Si alguno
    # pudo estar activo entonces, no se sabe para quién era: privado.
    if any(_pudo_estar_activo(o, doc.created_at) for o in otros):
        return privado
    return ("contrato", lease.id)


def _clasificar_documentos(SessionLocal) -> dict:
    """Da alcance (D-038) a cada documento que aún no lo tiene. Idempotente.

    Solo toca filas con `scope` NULL, así que la segunda corrida no hace nada
    y una fila ya clasificada (o subida después de D-038) nunca se
    reclasifica. No borra nada ni mueve bytes. Una sola transacción.
    """
    from .models import SharedDocument
    from .security import audit

    resumen = {"contrato": 0, "privado_propietario": 0}
    db = SessionLocal()
    try:
        try:
            pendientes = (db.query(SharedDocument)
                          .filter(SharedDocument.scope.is_(None))
                          .order_by(SharedDocument.id).all())
        except Exception:  # noqa: BLE001 — sin tabla o sin columna: nada que hacer
            db.rollback()
            return resumen
        for doc in pendientes:
            alcance, lease_id = _alcance_de_fila(db, doc)
            doc.scope = alcance
            doc.lease_id = lease_id
            resumen[alcance] += 1
        if pendientes:
            db.commit()
            audit(db, None, "shared_document.alcance_d038", actor=None,
                  object_type="shared_document",
                  meta=(f"contrato={resumen['contrato']} "
                        f"privado_propietario={resumen['privado_propietario']}"))
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return resumen


# --- Verificación ------------------------------------------------------------


def verificar_integridad_cuentas(SessionLocal, imprimir: bool = True) -> dict:
    """Busca deriva entre `properties.account_id` y la cuenta de su dueño.

    Solo lee. No corrige nada y no lanza: si el arranque se cayera por esto, un
    dato torcido dejaría la plataforma inaccesible en vez de avisando.

    Es lo único que detecta la deriva, porque `PRAGMA foreign_keys` devuelve 0
    en las dos bases y SQLite no impone ninguna de las claves declaradas.
    """
    from .models import Account, Property, RoleEnum, User

    db = SessionLocal()
    try:
        derivadas = (db.query(Property.id)
                     .join(User, User.id == Property.owner_id)
                     .filter(Property.account_id.isnot(None),
                             User.account_id.isnot(None),
                             Property.account_id != User.account_id)
                     .count())
        prop_sin_cuenta = db.query(Property).filter(Property.account_id.is_(None)).count()
        user_sin_cuenta = (db.query(User)
                           .filter(User.account_id.is_(None),
                                   User.role != RoleEnum.tenant)
                           .count())
        cuentas_huerfanas = 0
        for cuenta_id, in db.query(Account.id).all():
            tiene_props = db.query(Property.id).filter(
                Property.account_id == cuenta_id).first() is not None
            tiene_users = db.query(User.id).filter(
                User.account_id == cuenta_id).first() is not None
            if tiene_props and not tiene_users:
                cuentas_huerfanas += 1
    finally:
        db.close()

    hallazgos = {
        "propiedades_con_cuenta_derivada": derivadas,
        "propiedades_sin_cuenta": prop_sin_cuenta,
        "usuarios_sin_cuenta": user_sin_cuenta,
        "cuentas_con_propiedades_y_sin_usuarios": cuentas_huerfanas,
    }
    if imprimir and any(hallazgos.values()):
        print("=" * 72)
        print("AVISO DE INTEGRIDAD DE CUENTAS")
        for clave, valor in hallazgos.items():
            if valor:
                print(f"  {clave.replace('_', ' ')}: {valor}")
        print("  Nada se ha corregido automáticamente. Revisar antes de dar de")
        print("  alta clientes nuevos.")
        print("=" * 72)
    return hallazgos


# --- Punto de entrada --------------------------------------------------------


def migrar(engine, SessionLocal, verbose: bool = False) -> dict:
    """DDL + relleno + verificación. Idempotente: correrlo dos veces no cambia nada."""
    _ensure_account_columns(engine)
    _ensure_login_attempt_kind(engine)
    _ensure_columnas_e12(engine)
    _ensure_columnas_d037(engine)
    _ensure_columnas_d038(engine)
    _ensure_missing_indexes(engine)
    resumen = _backfill_accounts(engine, SessionLocal)
    # D-038. Fuera de la versión de esquema a propósito: depende de las
    # cuentas ya repartidas y solo toca filas sin clasificar, así que corre en
    # cada arranque sin costo y una fila que llegue tarde también se clasifica.
    resumen["documentos_d038"] = _clasificar_documentos(SessionLocal)
    if verbose and not resumen["omitida"]:
        print(f"  [migración E9] cuentas creadas: {resumen['cuentas_creadas']}, "
              f"usuarios asignados: {resumen['usuarios_asignados']}, "
              f"propiedades asignadas: {resumen['propiedades_asignadas']}")
        if resumen["inquilinos_sin_cuenta"]:
            print(f"  [migración E9] inquilinos sin cuenta resoluble: "
                  f"{resumen['inquilinos_sin_cuenta']} (se dejaron en NULL)")
    d038 = resumen["documentos_d038"]
    if verbose and any(d038.values()):
        print(f"  [migración D-038] documentos clasificados: contrato {d038['contrato']}, "
              f"solo propietario {d038['privado_propietario']}")
    resumen["integridad"] = verificar_integridad_cuentas(SessionLocal)
    return resumen


# --- Ensayo en seco ----------------------------------------------------------
#
# `python -m app.migrate --simular [ruta.db]`
#
# Obligatorio antes de arrancar contra la base real. Trabaja SIEMPRE sobre una
# copia; la original no se abre nunca en modo escritura.


def _radiografia(ruta: str) -> dict:
    """Tablas, columnas, índices y número de filas de una base."""
    import sqlite3

    con = sqlite3.connect(f"file:{ruta}?mode=ro", uri=True)
    try:
        tablas = sorted(r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"))
        foto = {"tablas": {}, "indices": sorted(
            r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND name NOT LIKE 'sqlite_%'"))}
        for t in tablas:
            cols = sorted(r[1] for r in con.execute(f"PRAGMA table_info({t})"))
            filas = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            foto["tablas"][t] = {"columnas": cols, "filas": filas}
        return foto
    finally:
        con.close()


def _diff(antes: dict, despues: dict) -> list[str]:
    lineas = []
    for t in sorted(set(despues["tablas"]) - set(antes["tablas"])):
        lineas.append(f"  + tabla {t}")
    for t in sorted(set(antes["tablas"]) & set(despues["tablas"])):
        nuevas = set(despues["tablas"][t]["columnas"]) - set(antes["tablas"][t]["columnas"])
        for c in sorted(nuevas):
            lineas.append(f"  + columna {t}.{c}")
        a, d = antes["tablas"][t]["filas"], despues["tablas"][t]["filas"]
        if a != d:
            lineas.append(f"  ~ filas {t}: {a} -> {d}")
    for i in sorted(set(despues["indices"]) - set(antes["indices"])):
        lineas.append(f"  + índice {i}")
    return lineas


def _simular(origen: str) -> int:
    import shutil
    import sys
    import tempfile

    from .backup import _snapshot

    if not os.path.exists(origen):
        print(f"ERROR: no existe {origen}")
        return 1

    tmp = tempfile.mkdtemp(prefix="aura_simular_")
    copia = os.path.join(tmp, "copia.db")
    info = _snapshot(origen, copia)
    print(f"Copia verificada de {origen}")
    print(f"  -> {copia}  ({info.get('bytes', 0):,} bytes)")
    print(f"  filas por tabla: {info.get('tables')}\n")

    antes = _radiografia(copia)

    # La app tiene que importarse DESPUÉS de fijar DATABASE_URL.
    os.environ["DATABASE_URL"] = f"sqlite:///{copia}"
    os.environ["APP_ENV"] = "dev"
    os.environ.setdefault("DATA_MODE", "mock")
    os.environ.setdefault("UPLOAD_DIR", os.path.join(tmp, "uploads"))
    from fastapi.testclient import TestClient

    from .main import app

    print("--- Primera pasada -------------------------------------------------")
    with TestClient(app):
        pass
    primera = _radiografia(copia)
    cambios = _diff(antes, primera)
    print("\n".join(cambios) if cambios else "  (sin cambios)")

    print("\n--- Segunda pasada sobre la MISMA copia (idempotencia) -------------")
    with TestClient(app):
        pass
    segunda = _radiografia(copia)
    repetidos = _diff(primera, segunda)
    print("\n".join(repetidos) if repetidos else "  (sin cambios)")

    fallos = []
    for tabla in ("users", "properties"):
        a = antes["tablas"].get(tabla, {}).get("filas")
        d = primera["tablas"].get(tabla, {}).get("filas")
        if a is not None and a != d:
            fallos.append(f"{tabla}: {a} -> {d} filas. Una migración no mueve filas de esta tabla.")
    if repetidos:
        fallos.append("la segunda pasada volvió a cambiar la base: no es idempotente.")

    print("\n" + "=" * 72)
    if fallos:
        for f in fallos:
            print(f"FALLO: {f}")
        print("=" * 72)
        return 1
    print("El ensayo pasa: la migración es idempotente y no mueve filas de")
    print("`users` ni de `properties`. La base original nunca se abrió para")
    print("escritura.")
    print("=" * 72)
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    import sys

    if "--simular" not in sys.argv:
        print("Uso: python -m app.migrate --simular [ruta_a_la_base]")
        raise SystemExit(2)
    extra = [a for a in sys.argv[1:] if not a.startswith("-")]
    destino = extra[0] if extra else os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "platform.db")
    raise SystemExit(_simular(destino))
