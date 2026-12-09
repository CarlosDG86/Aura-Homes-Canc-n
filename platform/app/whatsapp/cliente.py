"""Cliente de la API de WhatsApp Cloud (Meta) — envío, fotos y firma.

## Dos transportes, un solo punto de decisión

Todo mensaje saliente pasa por `_registrar_y_enviar`, que **primero escribe la
fila en la bitácora** (`whatsapp_messages`) y solo después, si corresponde,
llama a Meta. Hay tres desenlaces y ninguno más:

- `DATA_MODE` distinto de `live` → **simulación**: se escribe la fila y nada
  sale de la máquina. Es el candado 6 ampliado (D-036): con datos de prueba,
  ni siquiera un número mal tecleado puede recibir un mensaje.
- `live` sin las variables del canal → `canal_apagado`: se registra el intento
  y no se llama a nadie. La plataforma funciona igual sin WhatsApp.
- `live` con las variables → `_transporte_live`, la ÚNICA función de este
  archivo que abre una conexión saliente para enviar. Las pruebas la
  sustituyen por una trampa que falla si alguien la invoca en simulación.

Excepción explícita, apagada por omisión: el **modo de prueba con teléfonos
reales** (`WHATSAPP_MODO_PRUEBA`, ver `modo_prueba_activo`). En simulación, y
solo hacia los números de `WHATSAPP_PRUEBA_NUMEROS`, el mensaje sale por
`_transporte_live`; a cualquier otro número sigue siendo simulado.

## Qué se guarda

El cuerpo del mensaje se guarda **solo en simulación**, igual que
`outbox_emails`: con datos reales llevaría el nombre del inquilino, lo que
le pasa en su casa y sus palabras textuales, y la bitácora es para saber qué
salió y si llegó, no para duplicar la conversación. En `meta` va únicamente lo
que no es dato personal: los botones ofrecidos y el nombre de la plantilla.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Iterable, Optional, Sequence, Tuple

from ..mockmode import is_mock

#: Versión de la Graph API. Constante a propósito: Meta retira versiones cada
#: dos años y cambiarla debe ser una decisión visible en un diff, no algo que
#: se mueva solo por una variable de entorno olvidada.
GRAPH_API_VERSION = "v21.0"
GRAPH_BASE = f"https://graph.facebook.com/{GRAPH_API_VERSION}"

#: Tiempo máximo de una llamada a Meta. Corto: los avisos se envían dentro de
#: la petición web del propietario y no pueden dejarlo esperando.
TIMEOUT_S = 8.0

#: Límites de Meta para mensajes interactivos.
MAX_BOTONES = 3
MAX_TITULO_BOTON = 20
MAX_CUERPO_TEXTO = 4096
MAX_CUERPO_BOTONES = 1024

#: Idioma de las plantillas. Español de México: es lo que Meta aprueba y lo
#: que lee un inquilino en Cancún.
IDIOMA_PLANTILLAS = "es_MX"


class MediaNoDisponible(Exception):
    """No se pudo obtener la foto (caducó, era muy grande o Meta no respondió)."""


# --- Configuración -----------------------------------------------------------


def _env(nombre: str) -> str:
    return os.environ.get(nombre, "").strip()


def phone_number_id() -> str:
    return _env("WHATSAPP_PHONE_NUMBER_ID")


def token() -> str:
    return _env("WHATSAPP_TOKEN")


def app_secret() -> str:
    return _env("WHATSAPP_APP_SECRET")


def verify_token() -> str:
    return _env("WHATSAPP_VERIFY_TOKEN")


def display_number() -> str:
    """Número de la plataforma en dígitos, para el enlace `wa.me`."""
    return re.sub(r"\D", "", _env("WHATSAPP_DISPLAY_NUMBER"))


def canal_configurado() -> bool:
    """¿Hay con qué hablar con Meta? Sin esto el canal queda apagado."""
    return bool(phone_number_id() and token())


# --- Teléfonos ---------------------------------------------------------------


#: El rango reservado de pruebas (`mockmode.MOCK_PHONE_RE`) con el «1» de México.
_RESERVADO_CON_1 = re.compile(r"^52155501\d{6}$")


def normalizar_telefono(crudo: str) -> Optional[str]:
    """Teléfono en E.164 (`+52...`), o `None` si no parece un teléfono.

    Meta entrega el número sin `+`. Los móviles mexicanos a veces llegan con
    el «1» de marcación antigua (`521...`); se quita para que un mismo
    teléfono no figure dos veces con formatos distintos. Vale para un móvil
    real (13 dígitos con el «1») y para el rango reservado de pruebas
    `+52 555 01XX XXXX` escrito con el «1» (`52155501…`, 14 dígitos), para
    poder probar ese formato sin usar números con forma de línea real.
    """
    digitos = re.sub(r"\D", "", crudo or "")
    if digitos.startswith("521") and (len(digitos) == 13 or _RESERVADO_CON_1.match(digitos)):
        digitos = "52" + digitos[3:]
    if not 8 <= len(digitos) <= 15:
        return None
    return "+" + digitos


def _destino(telefono_e164: str) -> str:
    return re.sub(r"\D", "", telefono_e164 or "")


# --- Modo de prueba con teléfonos reales (CEO, 2026-12-08) -------------------
#
# En simulación nada sale hacia Meta. Para probar el bot con teléfonos de
# verdad (los del CEO y su equipo) sin pasar a `live` —que exige Legal— existe
# este modo, APAGADO por omisión. Solo se activa si se cumplen TODAS:
#
# - `DATA_MODE=mock` (en `live` el arranque se niega: ver
#   `validar_modo_prueba_al_arrancar`);
# - `WHATSAPP_MODO_PRUEBA=1`;
# - `WHATSAPP_PRUEBA_NUMEROS` con al menos un número (E.164, separados por
#   comas; NUNCA números reales en el repositorio);
# - credenciales del canal (`WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_TOKEN`) y
#   `WHATSAPP_APP_SECRET`, para que los webhooks entrantes se verifiquen.
#
# Activo: los mensajes a números de la lista salen de verdad (y se registran
# como siempre); a cualquier otro número no sale nada (simulado). Los webhooks
# de números fuera de la lista se ignoran sin procesar, y la descarga real de
# fotos solo se hace para remitentes de la lista. La IA sigue apagada salvo
# `WHATSAPP_MOCK_ALLOW_AI=1`.


def modo_prueba_solicitado() -> bool:
    return _env("WHATSAPP_MODO_PRUEBA").lower() in {"1", "true", "yes", "si", "sí"}


def numeros_prueba() -> frozenset:
    """La lista, normalizada igual que los entrantes (`521…` y `52…` coinciden)."""
    crudos = _env("WHATSAPP_PRUEBA_NUMEROS").split(",")
    return frozenset(n for n in (normalizar_telefono(c) for c in crudos if c.strip()) if n)


def estado_modo_prueba() -> Tuple[bool, str]:
    """`(activo, motivo)`. El motivo dice la causa exacta; nunca incluye números.

    Lo usan el arranque (log) y el simulador del administrador (N1 de QA): si
    alguien pone `WHATSAPP_MODO_PRUEBA=1` y algo falta, el modo queda apagado
    —es lo seguro— pero se dice por qué.
    """
    if not modo_prueba_solicitado():
        return False, "apagado (WHATSAPP_MODO_PRUEBA no está en 1)"
    if not is_mock():
        return False, "no se admite con DATA_MODE=live"
    faltan = [n for n, v in (("WHATSAPP_PHONE_NUMBER_ID", phone_number_id()),
                             ("WHATSAPP_TOKEN", token()),
                             ("WHATSAPP_APP_SECRET", app_secret())) if not v]
    if faltan:
        return False, "inactivo: falta " + ", ".join(faltan)
    entradas = [c for c in _env("WHATSAPP_PRUEBA_NUMEROS").split(",") if c.strip()]
    if not entradas:
        return False, "inactivo: WHATSAPP_PRUEBA_NUMEROS está vacía"
    invalidas = sum(1 for c in entradas if normalizar_telefono(c) is None)
    validos = len(numeros_prueba())
    if not validos:
        return False, ("inactivo: ningún número válido en WHATSAPP_PRUEBA_NUMEROS "
                       "(van en E.164, separados por comas)")
    aviso = (f"; {invalidas} entrada(s) inválida(s) ignorada(s) (separa con comas)"
             if invalidas else "")
    return True, f"ACTIVO con {validos} número(s){aviso}"


def modo_prueba_activo() -> bool:
    """¿Está activo el modo de prueba con teléfonos reales? (todas las condiciones)."""
    return estado_modo_prueba()[0]


def es_numero_prueba(telefono: str) -> bool:
    """`True` solo con el modo activo y si `telefono` está en la lista."""
    if not modo_prueba_activo():
        return False
    tel = normalizar_telefono(telefono or "")
    return bool(tel) and tel in numeros_prueba()


def validar_modo_prueba_al_arrancar() -> None:
    """En `live` el modo de prueba no tiene sentido: se niega a arrancar.

    Con datos reales todo sale a todos; dejar la variable puesta haría creer
    que los envíos siguen limitados a una lista. Mejor un error claro.
    """
    if modo_prueba_solicitado() and not is_mock():
        raise RuntimeError(
            "WHATSAPP_MODO_PRUEBA solo se admite con DATA_MODE=mock. Quítala para "
            "arrancar con datos reales.")


# --- Plantillas (las registra el CEO en Meta) --------------------------------
#
# Fuera de la ventana de 24 horas desde el último mensaje de la persona, Meta
# solo permite plantillas aprobadas. Los avisos de la plataforma (ticket
# nuevo, emergencia, mensaje, comentario, cambio de estado) llegan casi
# siempre fuera de esa ventana, así que se envían SIEMPRE como plantilla: así
# el comportamiento no depende de cuándo escribió la persona por última vez.
#
# Este diccionario es la fuente de verdad de los textos que el CEO somete a
# Meta. Si un texto cambia aquí, hay que volver a someterlo allá.

PLANTILLAS = {
    "aura_ticket_nuevo": {
        "categoria": "UTILITY",
        "cuerpo": ("Nuevo reporte {{1}} en {{2}}.\n"
                   "Prioridad: {{3}}.\n"
                   "{{4}}\n\n"
                   "Para comentar en el reporte, responde deslizando este mensaje."),
        "ejemplo": ["TCK-2026-0012", "Casa Palmas", "media", "Gotea la llave del lavabo"],
    },
    "aura_emergencia": {
        "categoria": "UTILITY",
        "cuerpo": ("EMERGENCIA reportada en {{1}} (reporte {{2}}):\n"
                   "{{3}}\n\n"
                   "Tu inquilino ya recibió los pasos de seguridad. Comunícate con "
                   "él cuanto antes. Para comentar en el reporte, responde deslizando "
                   "este mensaje."),
        "ejemplo": ["Casa Palmas", "TCK-2026-0013", "Huele a gas en la cocina"],
    },
    "aura_mensaje_inquilino": {
        "categoria": "UTILITY",
        "cuerpo": ("Mensaje de tu inquilino {{1}} ({{2}}):\n"
                   "«{{3}}»\n\n"
                   "Para contestarle, responde deslizando este mensaje."),
        "ejemplo": ["Ana López", "Casa Palmas", "¿Puedo pasar a dejar la renta el lunes?"],
    },
    "aura_mensaje_propietario": {
        "categoria": "UTILITY",
        "cuerpo": ("Tu propietario te escribió:\n"
                   "«{{1}}»\n\n"
                   "Para contestarle, responde deslizando este mensaje."),
        "ejemplo": ["El jueves pasa el plomero entre 10 y 12."],
    },
    "aura_comentario_ticket": {
        "categoria": "UTILITY",
        # Meta rechaza cuerpos que terminan en variable: de ahí la última línea.
        "cuerpo": ("Hay un comentario nuevo en tu reporte {{1}}:\n"
                   "«{{2}}»\n\n"
                   "Para contestar, responde deslizando este mensaje."),
        "ejemplo": ["TCK-2026-0012", "Mañana a las 10 va el plomero."],
    },
    "aura_estado_ticket": {
        "categoria": "UTILITY",
        "cuerpo": ("Tu reporte {{1}} ({{2}}) ahora está: {{3}}.\n\n"
                   "Puedes ver el detalle en la plataforma."),
        "ejemplo": ["TCK-2026-0012", "Gotea la llave del lavabo", "En progreso"],
    },
    "aura_documento_nuevo": {
        "categoria": "UTILITY",
        # MODULO_DOCUMENTOS.md §6 la proponía empezando por el nombre; Meta
        # rechaza cuerpos que empiezan o terminan en variable, de ahí el
        # «Documento nuevo:» delante y la última línea.
        "cuerpo": ("Documento nuevo: {{1}} subió un documento ({{2}}) al expediente "
                   "de {{3}}.\n\n"
                   "Puedes verlo y descargarlo en la plataforma, en «Documentos»."),
        "ejemplo": ["Ana López", "Recibo de pago", "Casa Palmas"],
    },
}


def _limpiar_variable(valor) -> str:
    """Meta rechaza variables vacías, con saltos de línea o tabuladores."""
    texto = re.sub(r"[\r\n\t]+", " ", str(valor or "")).strip()
    texto = re.sub(r" {4,}", "   ", texto)
    return (texto or "—")[:500]


def render_plantilla(nombre: str, variables: Sequence) -> str:
    cuerpo = PLANTILLAS[nombre]["cuerpo"]
    for i, valor in enumerate(variables, start=1):
        cuerpo = cuerpo.replace("{{%d}}" % i, _limpiar_variable(valor))
    return cuerpo


# --- Envío -------------------------------------------------------------------


def _ahora() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _transporte_live(payload: dict) -> str:
    """Llama a Meta. Devuelve el `wa_message_id` que asigna Meta.

    Única salida de red para enviar. Solo se alcanza a través de
    `_registrar_y_enviar`: en `live` con el canal configurado, o en
    simulación hacia un número de la lista del modo de prueba
    (`es_numero_prueba`).
    """
    import httpx

    r = httpx.post(
        f"{GRAPH_BASE}/{phone_number_id()}/messages",
        headers={"Authorization": f"Bearer {token()}"},
        json=payload,
        timeout=TIMEOUT_S,
    )
    if r.status_code >= 400:
        # Solo el código y el tipo de error de Meta: el cuerpo completo puede
        # repetir el texto enviado, que con datos reales no se guarda.
        try:
            err = r.json().get("error", {})
            detalle = f"{err.get('code')} {err.get('type')}"
        except ValueError:
            detalle = "sin detalle"
        raise RuntimeError(f"Meta respondió {r.status_code} ({detalle})")
    datos = r.json()
    return datos["messages"][0]["id"]


def _registrar_y_enviar(db, telefono: str, payload: dict, *, kind: str, cuerpo: str,
                        meta: Optional[dict] = None, user_id: Optional[int] = None,
                        object_type: Optional[str] = None,
                        object_id: Optional[int] = None):
    """Escribe la bitácora y, solo si toca, envía. Nunca lanza por un fallo de Meta.

    Devuelve la fila de `WhatsAppMessage`. Su `wa_message_id` es lo que Meta
    devolverá como `context.id` cuando la persona responda citando este
    mensaje: así se sabe a qué ticket o mensaje va la respuesta.
    """
    from ..models import WhatsAppMessage

    fila = WhatsAppMessage(
        direction="out", phone_e164=telefono, user_id=user_id, kind=kind,
        object_type=object_type, object_id=object_id,
        body=cuerpo if is_mock() else None,
        meta=json.dumps(meta, ensure_ascii=False) if meta else None,
        created_at=_ahora(),
    )
    if is_mock() and not es_numero_prueba(telefono):
        # Identificador propio con prefijo inconfundible: si alguna vez una
        # fila simulada apareciera en la base real, se reconoce a simple vista.
        fila.wa_message_id = f"sim-out-{uuid.uuid4().hex}"
        fila.status = "simulado"
    elif not canal_configurado():
        fila.status = "canal_apagado"
    else:
        # `live`, o modo de prueba con un número de la lista: sale de verdad.
        payload = {"messaging_product": "whatsapp", "recipient_type": "individual",
                   "to": _destino(telefono), **payload}
        try:
            fila.wa_message_id = _transporte_live(payload)
            fila.status = "enviado"
        except Exception as exc:  # noqa: BLE001 — un fallo de Meta no tumba nada
            fila.status = "error"
            fila.error = f"{type(exc).__name__}: {exc}"[:300]
    db.add(fila)
    db.commit()
    return fila


#: Estados de `WhatsAppMessage` que cuentan como «el mensaje salió».
ESTADOS_ENVIADO = ("enviado", "simulado")


def fue_enviado(fila) -> bool:
    """`True` si el mensaje salió (o se simuló). `canal_apagado` y `error`, no."""
    return getattr(fila, "status", None) in ESTADOS_ENVIADO


def enviar_texto(db, telefono: str, texto: str, **kw):
    texto = (texto or "")[:MAX_CUERPO_TEXTO]
    return _registrar_y_enviar(
        db, telefono, {"type": "text", "text": {"body": texto, "preview_url": False}},
        kind=kw.pop("kind", "texto"), cuerpo=texto, **kw)


def enviar_botones(db, telefono: str, texto: str, botones: Iterable[Tuple[str, str]], **kw):
    """Mensaje con hasta tres botones de respuesta `(id, título)`.

    Pasar de tres o de 20 caracteres es un error de programación, no algo que
    deba recortarse en silencio: Meta rechazaría el mensaje entero y la
    persona se quedaría sin respuesta.
    """
    botones = list(botones)
    if not 1 <= len(botones) <= MAX_BOTONES:
        raise ValueError(f"WhatsApp admite de 1 a {MAX_BOTONES} botones ({len(botones)}).")
    for _id, titulo in botones:
        if len(titulo) > MAX_TITULO_BOTON:
            raise ValueError(f"Título de botón demasiado largo: «{titulo}».")
    texto = (texto or "")[:MAX_CUERPO_BOTONES]
    payload = {
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": texto},
            "action": {"buttons": [{"type": "reply", "reply": {"id": i, "title": t}}
                                   for i, t in botones]},
        },
    }
    meta = {"botones": [{"id": i, "titulo": t} for i, t in botones]}
    return _registrar_y_enviar(db, telefono, payload, kind=kw.pop("kind", "botones"),
                               cuerpo=texto, meta=meta, **kw)


def enviar_plantilla(db, telefono: str, nombre: str, variables: Sequence, **kw):
    """Plantilla aprobada por Meta. En simulación se guarda el texto ya armado."""
    if nombre not in PLANTILLAS:
        raise ValueError(f"Plantilla desconocida: {nombre}")
    limpias = [_limpiar_variable(v) for v in variables]
    payload = {
        "type": "template",
        "template": {
            "name": nombre,
            "language": {"code": IDIOMA_PLANTILLAS},
            "components": [{"type": "body",
                            "parameters": [{"type": "text", "text": v} for v in limpias]}],
        },
    }
    return _registrar_y_enviar(db, telefono, payload, kind=kw.pop("kind", "plantilla"),
                               cuerpo=render_plantilla(nombre, limpias),
                               meta={"plantilla": nombre}, **kw)


# --- Fotos -------------------------------------------------------------------

#: Fotos «subidas» desde el simulador. En memoria y acotado: el simulador
#: procesa en la misma petición, así que la foto se consume enseguida, y un
#: tope evita que un uso prolongado acumule imágenes en el proceso.
_MEDIA_SIMULADA: "OrderedDict[str, Tuple[bytes, str]]" = OrderedDict()
_MEDIA_SIMULADA_MAX = 20


def registrar_media_simulada(datos: bytes, mime: str = "image/jpeg") -> str:
    """Guarda una foto o un PDF para que el bot lo «descargue» como si viniera de Meta."""
    media_id = f"sim-media-{uuid.uuid4().hex}"
    _MEDIA_SIMULADA[media_id] = (datos, mime)
    while len(_MEDIA_SIMULADA) > _MEDIA_SIMULADA_MAX:
        _MEDIA_SIMULADA.popitem(last=False)
    return media_id


def _descarga_live(media_id: str, max_bytes: int) -> Tuple[bytes, str]:
    """Dos pasos, como exige Meta: pedir la URL temporal y luego los bytes."""
    import httpx

    cab = {"Authorization": f"Bearer {token()}"}
    r = httpx.get(f"{GRAPH_BASE}/{media_id}", headers=cab, timeout=TIMEOUT_S)
    if r.status_code >= 400:
        raise MediaNoDisponible(f"Meta respondió {r.status_code} al pedir la foto.")
    info = r.json()
    if int(info.get("file_size") or 0) > max_bytes:
        raise MediaNoDisponible("La foto supera el tamaño máximo.")
    datos = b""
    with httpx.stream("GET", info["url"], headers=cab, timeout=TIMEOUT_S) as resp:
        if resp.status_code >= 400:
            raise MediaNoDisponible(f"Meta respondió {resp.status_code} al bajar la foto.")
        for trozo in resp.iter_bytes():
            datos += trozo
            # Se corta al pasar el tope aunque Meta haya declarado otro
            # tamaño: lo declarado no es lo que llega.
            if len(datos) > max_bytes:
                raise MediaNoDisponible("La foto supera el tamaño máximo.")
    return datos, info.get("mime_type") or ""


def descargar_media(media_id: str, max_bytes: Optional[int] = None,
                    telefono: Optional[str] = None) -> Tuple[bytes, str]:
    """Bytes y tipo MIME de una foto o documento recibido. Lanza `MediaNoDisponible`.

    En simulación se LEE sin consumir: un documento se descarga al confirmar,
    varios turnos después de llegar, y la persona puede volver atrás. El tope
    de 20 entradas sigue acotando la memoria.
    """
    from ..uploads import MAX_BYTES

    if is_mock() and not (media_id not in _MEDIA_SIMULADA and es_numero_prueba(telefono or "")):
        # En simulación, la foto real solo se baja si la mandó un número de la
        # lista del modo de prueba; si no, solo existen las del simulador.
        if media_id not in _MEDIA_SIMULADA:
            raise MediaNoDisponible("El archivo simulado ya no está disponible.")
        datos, mime = _MEDIA_SIMULADA[media_id]
        if max_bytes is not None and len(datos) > max_bytes:
            raise MediaNoDisponible("El archivo supera el tamaño máximo.")
        return datos, mime
    if not canal_configurado():
        raise MediaNoDisponible("El canal de WhatsApp no está configurado.")
    try:
        return _descarga_live(media_id, max_bytes or MAX_BYTES)
    except MediaNoDisponible:
        raise
    except Exception as exc:  # noqa: BLE001
        raise MediaNoDisponible(f"No se pudo bajar la foto ({type(exc).__name__}).")


# --- Firma del webhook -------------------------------------------------------


def verificar_firma(cuerpo: bytes, cabecera: Optional[str], secreto: str) -> bool:
    """`X-Hub-Signature-256` = `sha256=` + HMAC-SHA256(cuerpo, app secret).

    Comparación en tiempo constante: una comparación normal se detiene en el
    primer carácter distinto, y el tiempo de respuesta revelaría cuántos
    caracteres de la firma acertó quien la está adivinando.
    """
    if not secreto or not cabecera or not cabecera.startswith("sha256="):
        return False
    esperada = hmac.new(secreto.encode("utf-8"), cuerpo or b"", hashlib.sha256).hexdigest()
    # Se comparan bytes, no `str`: `compare_digest` lanza TypeError con texto
    # no ASCII, y una cabecera basura debe ser un 401, nunca un 500.
    try:
        recibida = cabecera[len("sha256="):].strip().lower().encode("utf-8")
        return hmac.compare_digest(esperada.encode("ascii"), recibida)
    except (TypeError, ValueError, UnicodeError):
        return False


def firmar(cuerpo: bytes, secreto: str) -> str:
    """La firma que Meta pondría. La usan el simulador y las pruebas."""
    return "sha256=" + hmac.new(secreto.encode("utf-8"), cuerpo, hashlib.sha256).hexdigest()
