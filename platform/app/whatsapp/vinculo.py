"""Vinculación de teléfonos: quién es quién en WhatsApp (FASE_B §4).

**El teléfono no da identidad por sí solo.** Un número solo actúa en nombre de
alguien después de que esa persona, con su sesión iniciada en la plataforma,
genere un código de un solo uso y lo envíe desde ese teléfono. Así se prueba
a la vez que controla la cuenta (generó el código) y el teléfono (lo envió).

## El código

`AURA-NNNNNN`: seis dígitos, diez minutos, un solo uso. Se guarda como
HMAC-SHA256 con `SECRET_KEY` y no como SHA-256 simple: con solo un millón de
códigos posibles, un hash sin llave se invierte probando todos en un segundo,
así que quien leyera la base podría usar un código vivo. Con la llave del
servidor, la base sola no basta.

Seis dígitos son adivinables por fuerza bruta si nada lo frena. Por eso cada
teléfono tiene un tope de intentos fallidos por hora (`MAX_FALLOS_POR_HORA`):
con cinco intentos, la probabilidad de acertar un código vivo es del orden de
uno entre doscientos mil.

## Nunca se borra

Un vínculo se **revoca** (`revoked_at` + motivo). Es la constancia de qué
número habló en nombre de quién y durante cuánto tiempo, y es lo que permite
responder «¿quién creó este ticket por WhatsApp?» meses después.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from ..mockmode import MOCK_PHONE_RE, is_mock

VIGENCIA_MIN = 10
MAX_FALLOS_POR_HORA = 5

#: Se busca en cualquier parte del texto: el enlace `wa.me` precarga el
#: código, pero la persona puede añadir un «hola» delante sin pensarlo.
CODIGO_RE = re.compile(r"\bAURA-(\d{6})\b", re.IGNORECASE)

#: Roles que pueden vincular. El administrador queda fuera: su alcance es
#: TODA la plataforma, y un teléfono robado con ese alcance sería una fuga
#: completa por un canal sin segundo factor.
ROLES_VINCULABLES = ("tenant", "owner")

# Resultados de `consumir_codigo`. Texto y no Enum: se escriben en la
# bitácora y se comparan en las pruebas.
OK = "ok"
YA_VINCULADO = "ya_vinculado"
INVALIDO = "invalido"
BLOQUEADO = "bloqueado"
TELEFONO_NO_PERMITIDO = "telefono_no_permitido"
TELEFONO_OCUPADO = "telefono_ocupado"


def _ahora() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _hash(codigo: str) -> str:
    llave = os.environ.get("SECRET_KEY", "dev-insecure-secret-key-change-me").encode("utf-8")
    return hmac.new(llave, codigo.strip().upper().encode("utf-8"), hashlib.sha256).hexdigest()


def _rol(user) -> str:
    rol = getattr(user, "role", None)
    return getattr(rol, "value", rol)


def puede_vincular(user) -> bool:
    return bool(user) and getattr(user, "is_active", False) and _rol(user) in ROLES_VINCULABLES


# --- Consultas ---------------------------------------------------------------


def vinculo_activo_de_telefono(db, telefono: str):
    from ..models import WhatsAppLink

    return (db.query(WhatsAppLink)
            .filter(WhatsAppLink.phone_e164 == telefono, WhatsAppLink.revoked_at.is_(None))
            .first())


def vinculo_activo_de_usuario(db, user_id: int):
    from ..models import WhatsAppLink

    return (db.query(WhatsAppLink)
            .filter(WhatsAppLink.user_id == user_id, WhatsAppLink.revoked_at.is_(None))
            .order_by(WhatsAppLink.id.desc())
            .first())


# --- Código ------------------------------------------------------------------


def generar_codigo(db, user) -> str:
    """Emite un código nuevo y anula los anteriores sin usar de esa persona.

    Anular los previos evita que haya varios códigos vivos a la vez para la
    misma cuenta: cada uno es una oportunidad más para quien intente adivinar.
    """
    from ..models import WhatsAppLinkCode

    if not puede_vincular(user):
        raise ValueError("Este usuario no puede vincular WhatsApp.")
    ahora = _ahora()
    for viejo in (db.query(WhatsAppLinkCode)
                  .filter(WhatsAppLinkCode.user_id == user.id,
                          WhatsAppLinkCode.used_at.is_(None)).all()):
        viejo.used_at = ahora
        viejo.consumed_reason = "reemplazado"

    # Dos códigos vivos iguales de personas distintas harían ambigua la
    # búsqueda. Es improbable con un millón de valores, pero se descarta.
    for _ in range(10):
        codigo = f"AURA-{secrets.randbelow(1_000_000):06d}"
        h = _hash(codigo)
        choca = (db.query(WhatsAppLinkCode)
                 .filter(WhatsAppLinkCode.code_hash == h,
                         WhatsAppLinkCode.used_at.is_(None),
                         WhatsAppLinkCode.expires_at > ahora).first())
        if choca is None:
            break
    db.add(WhatsAppLinkCode(user_id=user.id, code_hash=h, created_at=ahora,
                            expires_at=ahora + timedelta(minutes=VIGENCIA_MIN)))
    db.commit()
    return codigo


def extraer_codigo(texto: str) -> Optional[str]:
    m = CODIGO_RE.search(texto or "")
    return f"AURA-{m.group(1)}" if m else None


def _fallos_recientes(db, telefono: str) -> int:
    """Intentos fallidos de este teléfono en la última hora.

    Se cuentan en la bitácora de WhatsApp (status `codigo_invalido`) y no en
    una tabla aparte: es la misma fila que ya registra el mensaje entrante.
    """
    from ..models import WhatsAppMessage

    desde = _ahora() - timedelta(hours=1)
    return (db.query(WhatsAppMessage)
            .filter(WhatsAppMessage.phone_e164 == telefono,
                    WhatsAppMessage.direction == "in",
                    WhatsAppMessage.status == "codigo_invalido",
                    WhatsAppMessage.created_at >= desde)
            .count())


def consumir_codigo(db, telefono: str, codigo: str) -> Tuple[str, Optional[object]]:
    """Valida el código y vincula el teléfono. Devuelve `(resultado, usuario)`.

    El orden de las comprobaciones importa: el freno por intentos va primero,
    para que un teléfono bloqueado no pueda seguir probando aunque acierte.
    """
    from ..models import User, WhatsAppLink, WhatsAppLinkCode

    if _fallos_recientes(db, telefono) >= MAX_FALLOS_POR_HORA:
        return BLOQUEADO, None

    # Candado 3 aplicado al canal: en simulación solo se vinculan teléfonos
    # del rango reservado, que no corresponden a ninguna línea real. Única
    # excepción: los de la lista del modo de prueba con teléfonos reales
    # (`cliente.es_numero_prueba`, solo con ese modo activo).
    from .cliente import es_numero_prueba

    if is_mock() and not (MOCK_PHONE_RE.match(telefono or "") or es_numero_prueba(telefono)):
        return TELEFONO_NO_PERMITIDO, None

    ahora = _ahora()
    fila = (db.query(WhatsAppLinkCode)
            .filter(WhatsAppLinkCode.code_hash == _hash(codigo),
                    WhatsAppLinkCode.used_at.is_(None),
                    WhatsAppLinkCode.expires_at > ahora)
            .first())
    user = db.get(User, fila.user_id) if fila else None
    if fila is None or not puede_vincular(user):
        return INVALIDO, None

    actual = vinculo_activo_de_telefono(db, telefono)
    if actual is not None and actual.user_id == user.id:
        fila.used_at = ahora
        fila.consumed_reason = "ya_vinculado"
        db.commit()
        return YA_VINCULADO, user
    if actual is not None:
        # No se reasigna en silencio (FASE_B §4.3): si el número habla hoy en
        # nombre de otra persona activa, esa persona tiene que soltarlo antes.
        # Si la otra persona está dada de baja, su vínculo ya no protege nada.
        otro = db.get(User, actual.user_id)
        if otro is not None and getattr(otro, "is_active", False):
            return TELEFONO_OCUPADO, None
        revocar(db, actual, "usuario_inactivo", commit=False)

    # Una persona, un teléfono: vincular uno nuevo sustituye al anterior.
    previo = vinculo_activo_de_usuario(db, user.id)
    if previo is not None:
        revocar(db, previo, "reemplazado", commit=False)

    db.add(WhatsAppLink(user_id=user.id, phone_e164=telefono, linked_at=ahora))
    fila.used_at = ahora
    fila.consumed_reason = "vinculado"
    db.commit()
    return OK, user


def revocar(db, vinculo, motivo: str, commit: bool = True) -> None:
    vinculo.revoked_at = _ahora()
    vinculo.revoked_reason = (motivo or "")[:40]
    if commit:
        db.commit()


def marcar_aviso_privacidad(db, vinculo) -> None:
    """Anota que este vínculo ya vio el aviso corto de privacidad (D-037).

    Solo la primera vez: la fecha que queda es cuándo se mostró, no la última
    vez que se repitió. Sin vínculo (no debería pasar) no hace nada.
    """
    if vinculo is None or getattr(vinculo, "privacy_notice_shown_at", None) is not None:
        return
    vinculo.privacy_notice_shown_at = _ahora()
    db.commit()


def desvincular_usuario(db, user_id: int, motivo: str) -> bool:
    """Revoca el vínculo activo de una persona. `False` si no tenía ninguno."""
    v = vinculo_activo_de_usuario(db, user_id)
    if v is None:
        return False
    revocar(db, v, motivo)
    return True


# --- Pantalla de perfil ------------------------------------------------------


def contexto_perfil(db, user, codigo: Optional[str] = None) -> dict:
    """Lo que necesita el bloque «WhatsApp» del perfil (inquilino y propietario)."""
    from . import cliente
    from ..mockmode import whatsapp_links_enabled

    v = vinculo_activo_de_usuario(db, user.id) if user else None
    numero = cliente.display_number()
    enlace = None
    # En simulación el enlace no se muestra aunque haya número: es el candado
    # 6 (enlaces de WhatsApp desactivados con datos de prueba).
    if codigo and numero and whatsapp_links_enabled():
        enlace = f"https://wa.me/{numero}?text={codigo}"
    return {
        "disponible": puede_vincular(user),
        "vinculado": v is not None,
        "telefono": v.phone_e164 if v else None,
        "desde": v.linked_at if v else None,
        "codigo": codigo,
        "vigencia_min": VIGENCIA_MIN,
        "enlace": enlace,
        "numero_configurado": bool(numero),
        "simulacion": is_mock(),
    }
