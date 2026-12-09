"""La conversación por WhatsApp: una máquina de estados por teléfono (FASE_B §5).

El mismo código atiende el webhook de Meta y el simulador del administrador;
lo único que cambia es el transporte de `cliente.py`.

## Reglas que este archivo no puede romper

- **Identidad solo por vínculo.** Un número sin vínculo activo, o vinculado a
  alguien dado de baja, recibe la misma respuesta genérica que un número que
  nunca existió. Nada en ella confirma que haya una cuenta detrás.
- **Aislamiento por `scoping.py`.** Cada lectura de tickets, arrendamientos y
  personas pasa por `scoped_*` con el usuario vinculado. Un folio ajeno y uno
  inexistente reciben exactamente el mismo texto.
- **La casa sale del arrendamiento activo**, nunca de lo que escriba la persona.
- **Un plan nunca impide reportar.** El menú guiado está en todos los planes;
  la IA solo en los «+» (D-031) y, si falla, se cae al menú guiado.
- **Emergencias primero.** Ver `_emergencia`: los pasos de seguridad salen
  antes de crear el ticket, y «cancelar» después de una emergencia no la
  retira (el propietario ya fue avisado).
- **Sin IA en simulación** salvo `WHATSAPP_MOCK_ALLOW_AI=1` (ver
  `ia_permitida_en_modo`): «nada sale de la máquina» vale también para
  Anthropic, no solo para Meta.
- **El interruptor `TENANT_MODULE_ENABLED` apaga también este canal** para
  inquilinos (ni se les atiende ni se les avisa). Los propietarios siguen.
- **Solo fotos de un reporte (D-037).** Un documento, o una foto que llega
  fuera de un reporte, no se descarga ni se guarda: se contesta con el enlace
  a «Documentos» de la plataforma. Antes de la primera foto de cada persona
  va el aviso corto de privacidad; en una emergencia, después de la seguridad.

## Desviación consciente de la especificación

FASE_B §2.4 dice que el ticket se crea al confirmar con un botón, y §2.6 que
una emergencia avisa al propietario «sin esperar a terminar el reporte». Las
dos no caben a la vez: un aviso sin ticket no tiene folio, no se puede
responder citándolo y no queda en ningún registro. Se resolvió a favor de la
seguridad: **ante una emergencia el ticket se crea de inmediato**, sin botón,
y lo que la persona mande después (fotos, detalles) se añade a ese ticket.
Un falso positivo cuesta un ticket de más; un falso negativo, una fuga de gas
esperando a que alguien pulse «Crear ticket».
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

from sqlalchemy.exc import IntegrityError

from .. import ai_agent
from ..mockmode import is_mock, tenant_module_enabled
from ..models import (
    Lease,
    LeaseStatusEnum,
    MaintenanceTicket,
    Message,
    Property,
    TicketEvent,
    TicketEventTypeEnum,
    TicketPhoto,
    TicketPriorityEnum,
    TicketSourceEnum,
    TicketStatusEnum,
    User,
    WhatsAppConversation,
    WhatsAppMessage,
)
from ..scoping import (active_lease_of, owner_of_property, scoped_leases, scoped_tickets,
                       scoped_users)
from . import cliente, vinculo

log = logging.getLogger("aura.whatsapp")

CADUCIDAD_MIN = 30

# Estados. Texto en la base, no Enum: añadir un paso no debe exigir tocarla.
MENU = "menu"
R_QUE = "r_que"            # guiado: qué pasa
R_DONDE = "r_donde"        # guiado: dónde
R_FOTOS = "r_fotos"        # guiado: fotos opcionales
R_IA = "r_ia"              # conversación con el asistente
R_CONFIRMAR = "r_confirmar"
EMERGENCIA = "emergencia"  # ticket ya creado; lo que llegue se le añade
M_ESCRIBIR = "m_escribir"  # mensaje al propietario

#: Estados del flujo que guardaba documentos por WhatsApp, retirado por D-037.
#: Ya no se entra en ellos; solo se reconocen para cerrar limpiamente una
#: conversación que se quedó a medias en uno el día del cambio.
ESTADOS_DOC_RETIRADOS = {"d_que", "d_casa", "d_categoria", "d_confirmar"}
ESTADOS_REPORTE = {R_QUE, R_DONDE, R_FOTOS, R_IA, R_CONFIRMAR, EMERGENCIA}

# Botones. Títulos de 20 caracteres como máximo (límite de Meta): por eso
# «Escribir al dueño» y no «Escribir al propietario», que tiene 23.
B_REPORTAR = ("t_reportar", "Reportar problema")
B_TICKETS = ("t_tickets", "Mis tickets")
B_MENSAJE = ("t_mensaje", "Escribir al dueño")
B_CREAR = ("r_crear", "Crear ticket")
B_CANCELAR = ("r_cancelar", "Cancelar")
B_PENDIENTES = ("o_pendientes", "Pendientes")
B_AYUDA = ("o_ayuda", "Ayuda")

MENU_INQUILINO = [B_REPORTAR, B_TICKETS, B_MENSAJE]
MENU_PROPIETARIO = [B_PENDIENTES, B_AYUDA]

# `document` no está aquí: tiene su propia respuesta (D-037, ver
# `_documento_no_se_recibe`), que dice dónde subirlo.
TIPOS_NO_SOPORTADOS = {"audio", "voice", "video", "sticker",
                       "location", "contacts", "unsupported"}

FOLIO_RE = re.compile(r"^\s*(TCK-\d{4}-\d{4,})\b[\s:,.-]*(.*)$", re.IGNORECASE | re.DOTALL)

# --- Textos ------------------------------------------------------------------
# Cortos, cálidos y en español llano. Los aprueba el CEO en el simulador.

T_GENERICO = ("Hola. Este número es el canal de mantenimiento de Aura Homes para "
              "inquilinos y propietarios registrados. Para usarlo, vincula tu teléfono "
              "desde «Mis datos» en la plataforma.")
T_NO_SOPORTADO = ("Por ahora solo puedo leer texto y las fotos de un reporte. ¿Me lo escribes, "
                  "por favor?")

# --- D-037: WhatsApp solo recibe fotos de tickets ----------------------------
#
# Un documento (o una foto que no es de un reporte) NO se guarda ni se deja en
# espera en disco: se contesta con dónde subirlo. WhatsApp es una puerta de
# entrada, no un archivo de documentos sensibles.

#: Ruta de «Documentos» de cada rol dentro de la plataforma.
RUTA_DOCUMENTOS = {"tenant": "/inquilino/documentos", "owner": "/owner/documentos"}

T_DOC_NO_SE_RECIBE = ("Por aquí no recibo documentos y no guardé el archivo. Los documentos van "
                      "en la plataforma, donde solo los ven tú y {otra}: {donde}")
T_DOC_EN_REPORTE = "Seguimos con tu reporte: mándame fotos del problema o escribe LISTO."
T_FOTO_FUERA = ("No guardé tu foto: por aquí solo recibo fotos dentro de un reporte de "
                "mantenimiento.\n\n"
                "- Si es un problema en la casa, toca «Reportar problema» y mándamela ahí.\n"
                "- Si es un documento (un recibo, un contrato), {donde}")

# Aviso corto de privacidad, antes del primer archivo de cada persona (D-037).
# TEXTO PENDIENTE DE APROBACIÓN del CEO y del abogado: es la base que dio el
# CEO el 2026-12-08. La dirección del aviso completo es la página real del
# sitio (`aviso-de-privacidad`), no `/es/privacidad`, que no existe; hoy el
# dominio está en «Próximamente» (D-035) y esa página no se sirve.
AVISO_PRIVACIDAD_URL = "aurahomes.com.mx/es/aviso-de-privacidad"
T_AVISO_PRIVACIDAD = (
    "Antes de mandar fotos: las usamos solo para atender tu reporte, se guardan 5 años "
    "después de que termine tu contrato y puedes pedir que las borremos. No mandes fotos "
    "de personas. Aviso completo: " + AVISO_PRIVACIDAD_URL
)
T_ERROR = "Perdón, algo falló de nuestro lado. Inténtalo de nuevo en un momento."
T_CADUCADA = "Retomamos desde el principio: la conversación anterior se cerró por inactividad."
T_SIN_ARRENDAMIENTO = ("No encontré un arrendamiento activo a tu nombre. Si crees que es un "
                       "error, avisa a tu propietario.")
T_PREGUNTA_QUE = "Cuéntame qué pasa, en pocas palabras. Si quieres, manda también una foto."
T_PREGUNTA_DONDE = "Gracias. ¿En qué parte de la casa es? (por ejemplo: baño, cocina, recámara)"
T_PREGUNTA_FOTOS = ("Si puedes, manda fotos del problema (hasta {max}). Cuando termines, "
                    "escribe LISTO. Si no tienes fotos, escribe LISTO.")
T_IA_INICIO = "Cuéntame qué pasa. Te haré unas preguntas para dejar el reporte claro."
T_IA_CAIDA = ("El asistente no está disponible en este momento; seguimos paso a paso.")
T_SEGURIDAD = (
    "Esto puede ser una emergencia. Primero tu seguridad:\n"
    "- Si huele a gas: no prendas luces ni aparatos, abre ventanas, cierra la llave del gas "
    "y sal de la casa.\n"
    "- Si hay humo o fuego: sal de inmediato.\n"
    "- Si hay chispas o cables expuestos: no los toques; si puedes hacerlo sin riesgo, baja "
    "el interruptor general.\n"
    "- Si sale mucha agua: cierra la llave de paso.\n"
    "Si alguien corre peligro, llama al 911."
)
#: Segundo mensaje, ya con folio. Va aparte para que los pasos de seguridad
#: salgan ANTES de crear el ticket y avisar al propietario (ver `_emergencia`).
T_EMERGENCIA_REGISTRADA = (
    "Ya avisé a tu propietario. Tu reporte es {ref}. Si puedes, manda fotos o más detalles "
    "aquí; cuando termines, escribe LISTO."
)
T_EMERGENCIA_CERRADA = (
    "Tu reporte {ref} ya se envió a tu propietario y sigue abierto: no se puede retirar desde "
    "aquí. Si la situación empeora, sal de la casa y llama al 911."
)
T_MODULO_APAGADO = ("Este servicio no está disponible por ahora. Si tienes una emergencia, "
                    "llama al 911 y comunícate directamente con tu propietario.")

#: Atajos del menú del inquilino. Escritos SOLOS son una orden, no contenido:
#: «reportar» no es la descripción de ningún problema.
ATAJOS_INQUILINO = {"1", "2", "3", "reportar", "reportar problema", "reportar un problema",
                    "mis tickets", "tickets",
                    "propietario", "dueño", "escribir al dueño", "escribir al propietario"}

PALABRAS_MENU = {"menu", "menú", "inicio", "hola", "buenas", "buenos dias", "buenos días",
                 "buenas tardes", "buenas noches", "opciones"}
PALABRAS_CANCELAR = {"cancelar", "cancela", "salir"}
PALABRAS_LISTO = {"listo", "ya", "termine", "terminé", "sin fotos", "no tengo fotos",
                  "no", "fin"}
PALABRAS_SI = {"si", "sí", "crear", "crear ticket", "ok", "va", "dale"}


def _ahora() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _norm(texto: str) -> str:
    return " ".join((texto or "").strip().lower().split()).strip(".!¡¿?")


def _rol(user) -> str:
    rol = getattr(user, "role", None)
    return getattr(rol, "value", rol)


def _nombre_corto(user) -> str:
    return (getattr(user, "name", "") or "").split(" ")[0] or "hola"


# --- Entrada -----------------------------------------------------------------


@dataclass
class Entrada:
    wa_id: str
    telefono: str
    tipo: str
    texto: str = ""
    boton_id: Optional[str] = None
    media_id: Optional[str] = None
    contexto_id: Optional[str] = None
    mime: str = ""

    @classmethod
    def de_meta(cls, msg: dict, telefono: str) -> "Entrada":
        tipo = msg.get("type") or "unsupported"
        e = cls(wa_id=msg.get("id"), telefono=telefono, tipo=tipo,
                contexto_id=(msg.get("context") or {}).get("id"))
        if tipo == "text":
            e.texto = (msg.get("text") or {}).get("body") or ""
        elif tipo == "interactive":
            inter = msg.get("interactive") or {}
            resp = inter.get("button_reply") or inter.get("list_reply") or {}
            e.boton_id = resp.get("id")
            e.texto = resp.get("title") or ""
        elif tipo == "button":
            # Botón de respuesta rápida dentro de una plantilla.
            b = msg.get("button") or {}
            e.boton_id = b.get("payload")
            e.texto = b.get("text") or ""
        elif tipo == "image":
            img = msg.get("image") or {}
            e.media_id = img.get("id")
            e.texto = img.get("caption") or ""
            e.mime = str(img.get("mime_type") or "")
        elif tipo == "document":
            # Solo se lee lo necesario para contestar: el archivo NO se
            # descarga (D-037). Ni el id de medio ni el nombre se guardan.
            doc = msg.get("document") or {}
            e.texto = doc.get("caption") or ""
        return e


@dataclass
class Turno:
    """Todo lo que necesita un paso de la conversación."""
    db: object
    entrada: Entrada
    fila: WhatsAppMessage
    user: Optional[User] = None
    conv: Optional[WhatsAppConversation] = None
    avisos: List[str] = field(default_factory=list)
    #: Vínculo activo del teléfono: ahí se anota cuándo vio el aviso de
    #: privacidad (D-037).
    vinculo: Optional[object] = None
    #: El aviso de privacidad tiene que ir en el siguiente mensaje (ver
    #: `_pedir_aviso_privacidad`). Nunca en uno de seguridad.
    aviso_privacidad: bool = False

    def _componer(self, t: str, kind: str) -> Tuple[str, bool]:
        """Texto final y si lleva el aviso de privacidad.

        El aviso NO se anota aquí como mostrado: eso pasa en `_tras_envio`,
        solo si el mensaje salió (B4). Si el envío falla, el vínculo sigue sin
        fecha y el aviso se vuelve a pedir en la siguiente ocasión.
        """
        partes = list(self.avisos)
        self.avisos = []
        con_aviso = False
        if self.aviso_privacidad and kind != "seguridad":
            # Antes del texto que pide fotos, no después: «antes de mandar».
            partes.append(T_AVISO_PRIVACIDAD)
            self.aviso_privacidad = False
            con_aviso = True
        return ("\n\n".join(partes + [t]) if partes else t), con_aviso

    def _tras_envio(self, fila, con_aviso: bool):
        """B4: el aviso se anota como mostrado solo si el mensaje salió."""
        if con_aviso and cliente.fue_enviado(fila):
            vinculo.marcar_aviso_privacidad(self.db, self.vinculo)
        return fila

    # Atajos de envío: todo lo que sale va al teléfono que escribió.
    def texto(self, t: str, **kw):
        t, con_aviso = self._componer(t, kw.get("kind", ""))
        return self._tras_envio(
            cliente.enviar_texto(self.db, self.entrada.telefono, t,
                                 user_id=getattr(self.user, "id", None), **kw), con_aviso)

    def botones(self, t: str, botones, **kw):
        t, con_aviso = self._componer(t, kw.get("kind", ""))
        return self._tras_envio(
            cliente.enviar_botones(self.db, self.entrada.telefono, t, botones,
                                   user_id=getattr(self.user, "id", None), **kw), con_aviso)

    # Estado de la conversación
    @property
    def estado(self) -> str:
        return self.conv.state if self.conv else MENU

    @property
    def datos(self) -> dict:
        try:
            return json.loads(self.conv.data or "{}")
        except ValueError:
            return {}

    def guardar(self, estado: str, datos: Optional[dict] = None) -> None:
        self.conv.state = estado
        self.conv.data = json.dumps(datos or {}, ensure_ascii=False)
        self.conv.updated_at = _ahora()
        self.db.commit()


# --- Entrada principal -------------------------------------------------------


def procesar_payload(db, payload: dict) -> int:
    """Procesa un cuerpo de webhook de Meta. Devuelve cuántos mensajes atendió."""
    purgar_abandonadas(db)
    atendidos = 0
    if not isinstance(payload, dict):
        log.warning("Webhook de WhatsApp con cuerpo que no es un objeto; se descarta.")
        return 0
    # Cada elemento se aísla: un mensaje con forma rara no puede llevarse por
    # delante al resto del lote, porque el webhook ya respondió 200 y Meta no
    # va a reintentar los que se pierdan.
    for entry in _lista(payload.get("entry")):
        try:
            for change in _lista(entry.get("changes")):
                value = change.get("value")
                if not isinstance(value, dict):
                    continue
                for st in _lista(value.get("statuses")):
                    _actualizar_entrega(db, st)
                for msg in value.get("messages") if isinstance(value.get("messages"), list) else []:
                    try:
                        if procesar_mensaje(db, msg):
                            atendidos += 1
                    except Exception:  # noqa: BLE001
                        log.exception("Mensaje de WhatsApp descartado por un fallo")
                        db.rollback()
        except Exception:  # noqa: BLE001
            log.exception("Entrada de webhook de WhatsApp descartada por un fallo")
            db.rollback()
    return atendidos


def _lista(valor) -> list:
    """Solo los diccionarios de una lista; cualquier otra cosa, lista vacía."""
    return [x for x in valor if isinstance(x, dict)] if isinstance(valor, list) else []


def _actualizar_entrega(db, st: dict) -> None:
    """Acuse de Meta (enviado, entregado, leído, fallido) sobre un saliente."""
    try:
        fila = (db.query(WhatsAppMessage)
                .filter(WhatsAppMessage.wa_message_id == st.get("id"),
                        WhatsAppMessage.direction == "out").first())
        if fila is None:
            return
        nuevo = str(st.get("status") or "")[:20]
        # «leído» no retrocede a «entregado» si los acuses llegan desordenados.
        if fila.status == "read" and nuevo in ("sent", "delivered"):
            return
        fila.status = nuevo
        errores = st.get("errors") or []
        if errores:
            # Solo código y título: el detalle de Meta puede citar el contenido.
            fila.error = f"{errores[0].get('code')} {errores[0].get('title')}"[:300]
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()


def procesar_mensaje(db, msg: dict) -> bool:
    """Un mensaje entrante. `False` si era un duplicado o no se pudo leer."""
    if not isinstance(msg, dict):
        return False
    wa_id = msg.get("id")
    if not isinstance(wa_id, str) or not wa_id or len(wa_id) > 128:
        return False
    telefono = cliente.normalizar_telefono(str(msg.get("from") or ""))
    if not telefono:
        return False
    # Idempotencia: Meta reintenta las entregas que no confirmamos a tiempo.
    if db.query(WhatsAppMessage.id).filter(WhatsAppMessage.wa_message_id == wa_id).first():
        return False

    e = Entrada.de_meta(msg, telefono)
    meta = {}
    if e.boton_id:
        meta["boton"] = e.boton_id
    if e.contexto_id:
        meta["cita"] = e.contexto_id
    fila = WhatsAppMessage(
        direction="in", wa_message_id=wa_id, phone_e164=telefono, kind=e.tipo,
        body=(e.texto or {"image": "[foto]", "document": "[documento]"}.get(e.tipo, f"[{e.tipo}]"))
        if is_mock() else None,
        meta=json.dumps(meta) if meta else None, status="recibido", created_at=_ahora())
    db.add(fila)
    try:
        db.commit()
    except IntegrityError:
        # Dos entregas del mismo mensaje procesándose a la vez: la segunda
        # choca con el índice único y se descarta aquí.
        db.rollback()
        return False

    t = Turno(db=db, entrada=e, fila=fila)
    try:
        _atender(t)
        if fila.status == "recibido":
            fila.status = "procesado"
        db.commit()
    except Exception as exc:  # noqa: BLE001
        log.exception("Fallo al atender un mensaje de WhatsApp")
        db.rollback()
        fila = db.get(WhatsAppMessage, fila.id)
        if fila is not None:
            fila.status = "error"
            fila.error = f"{type(exc).__name__}"[:300]
            db.commit()
        try:
            cliente.enviar_texto(db, telefono, T_ERROR)
        except Exception:  # noqa: BLE001
            db.rollback()
    return True


def _atender(t: Turno) -> None:
    db, e = t.db, t.entrada

    if e.tipo == "reaction":
        t.fila.status = "ignorado"
        return

    v = vinculo.vinculo_activo_de_telefono(db, e.telefono)
    user = db.get(User, v.user_id) if v else None
    identificado = user is not None and vinculo.puede_vincular(user)

    # Un código solo se interpreta como tal si el teléfono no habla aún por
    # nadie, o si el mensaje es esencialmente el código. Si no, «mi código
    # de portón es AURA-123456» dentro de un mensaje al propietario se
    # tragaría el mensaje y contaría como intento fallido.
    codigo = vinculo.extraer_codigo(e.texto)
    if codigo and not e.boton_id and (not identificado or _solo_codigo(e.texto)):
        _vincular(t, codigo)
        return

    # Sin vínculo, vinculado a alguien dado de baja o a un rol no vinculable:
    # la misma respuesta, para no confirmar que detrás hay una cuenta.
    if not identificado:
        t.fila.status = "desconocido"
        t.texto(T_GENERICO, kind="generico")
        return
    t.user = user
    t.vinculo = v
    t.fila.user_id = user.id

    if _norm(e.texto) == "baja" and not e.boton_id:
        vinculo.revocar(db, v, "baja_por_whatsapp")
        _conversacion(t, reiniciar=True)
        t.texto("Listo, este número ya no está vinculado y no recibirás avisos por aquí. "
                "Puedes volver a vincularlo cuando quieras desde «Mis datos» en la plataforma.",
                kind="baja")
        return

    # El interruptor del módulo de inquilinos apaga también este canal. Va
    # después de BAJA a propósito: desvincularse nunca debe depender de él.
    if _rol(user) == "tenant" and not tenant_module_enabled():
        t.fila.status = "modulo_apagado"
        t.texto(T_MODULO_APAGADO, kind="modulo_apagado")
        return

    _conversacion(t)
    if _rol(user) == "owner":
        _propietario(t)
    else:
        _inquilino(t)


def _solo_codigo(texto: str) -> bool:
    """¿El mensaje es solo el código (con, como mucho, un saludo)?"""
    resto = _norm(vinculo.CODIGO_RE.sub(" ", texto or "")).strip(" ,;:")
    return resto in ("", "hola", "buenas", "buen día", "buen dia")


def _vincular(t: Turno, codigo: str) -> None:
    resultado, user = vinculo.consumir_codigo(t.db, t.entrada.telefono, codigo)
    t.fila.status = {vinculo.INVALIDO: "codigo_invalido",
                     vinculo.BLOQUEADO: "codigo_bloqueado",
                     vinculo.TELEFONO_NO_PERMITIDO: "codigo_rechazado",
                     vinculo.TELEFONO_OCUPADO: "codigo_rechazado"}.get(resultado, "vinculado")
    if resultado in (vinculo.OK, vinculo.YA_VINCULADO):
        t.user = user
        t.vinculo = vinculo.vinculo_activo_de_telefono(t.db, t.entrada.telefono)
        t.fila.user_id = user.id
        _conversacion(t, reiniciar=True)
        saludo = ("Listo, {n}. Tu WhatsApp quedó vinculado a la plataforma."
                  if resultado == vinculo.OK else
                  "Este teléfono ya estaba vinculado a tu cuenta, {n}.").format(n=_nombre_corto(user))
        t.avisos.append(saludo)
        # D-037: el aviso de privacidad va en la confirmación del vínculo, antes
        # de que la persona pueda mandar ninguna foto.
        _pedir_aviso_privacidad(t)
        _menu(t)
        return
    textos = {
        vinculo.INVALIDO: ("Ese código no es válido o ya caducó. Genera uno nuevo en «Mis datos» "
                           "de la plataforma; dura {m} minutos.").format(m=vinculo.VIGENCIA_MIN),
        vinculo.BLOQUEADO: ("Hubo demasiados intentos con códigos incorrectos desde este "
                            "teléfono. Espera una hora e inténtalo de nuevo."),
        vinculo.TELEFONO_NO_PERMITIDO: ("Modo pruebas: solo se pueden vincular teléfonos del "
                                        "rango +52 555 01XX XXXX."),
        vinculo.TELEFONO_OCUPADO: ("Este teléfono ya está vinculado a otra persona. Para "
                                   "cambiarlo, primero hay que desvincularlo: escribe BAJA "
                                   "desde aquí o hazlo desde «Mis datos»."),
    }
    t.texto(textos[resultado], kind="vinculo")


def _conversacion(t: Turno, reiniciar: bool = False) -> None:
    """Carga (o crea) la conversación del teléfono y aplica la caducidad."""
    db = t.db
    conv = (db.query(WhatsAppConversation)
            .filter(WhatsAppConversation.phone_e164 == t.entrada.telefono).first())
    if conv is None:
        conv = WhatsAppConversation(phone_e164=t.entrada.telefono, user_id=t.user.id,
                                    state=MENU, data="{}", updated_at=_ahora())
        db.add(conv)
        db.commit()
    t.conv = conv
    caducada = (conv.state != MENU and conv.updated_at is not None
                and conv.updated_at < _ahora() - timedelta(minutes=CADUCIDAD_MIN))
    # Un teléfono que cambió de dueño no hereda la conversación del anterior.
    # Caducada por la purga (`purgar_abandonadas`): ya está en el menú y sin
    # archivos, pero la persona igual merece saber por qué no sigue donde iba.
    purgada = conv.state == MENU and bool(t.datos.get(MARCA_CADUCADA))
    # Una conversación que se quedó a medio guardar un documento el día de
    # D-037 vuelve al menú, y lo que tenía apartado se borra.
    retirada = conv.state in ESTADOS_DOC_RETIRADOS
    if reiniciar or caducada or purgada or retirada or conv.user_id != t.user.id:
        _descartar_fotos(t.datos)
        conv.user_id = t.user.id
        t.guardar(MENU, {})
        if (caducada or purgada) and not reiniciar:
            t.avisos.append(T_CADUCADA)


# --- Menús -------------------------------------------------------------------


def _menu(t: Turno, encabezado: Optional[str] = None) -> None:
    if _rol(t.user) == "owner":
        texto = encabezado or (f"Hola, {_nombre_corto(t.user)}. Aquí te llegan los reportes y "
                               "mensajes de tus inquilinos. Para responder a uno, deslízalo y "
                               "escribe tu respuesta.")
        t.botones(texto, MENU_PROPIETARIO, kind="menu")
    else:
        texto = encabezado or f"Hola, {_nombre_corto(t.user)}. ¿En qué te ayudo?"
        t.botones(texto, MENU_INQUILINO, kind="menu")


# --- Respuestas que citan un aviso ------------------------------------------


def _aviso_citado(t: Turno) -> Optional[WhatsAppMessage]:
    """El aviso saliente que la persona citó, si era para ella y apunta a algo."""
    cid = t.entrada.contexto_id
    if not cid:
        return None
    out = (t.db.query(WhatsAppMessage)
           .filter(WhatsAppMessage.wa_message_id == cid,
                   WhatsAppMessage.direction == "out").first())
    # Solo cuenta si ese aviso se le envió a ESTA persona. Un teléfono que
    # cambió de dueño no puede responder avisos que eran del anterior.
    if out is None or out.user_id != t.user.id or not out.object_type or not out.object_id:
        return None
    return out


def _comentar(t: Turno, ticket: MaintenanceTicket, texto: str) -> None:
    from .. import notificaciones
    from ..security import audit

    texto = texto.strip()[:2000]
    t.db.add(TicketEvent(ticket_id=ticket.id, actor_user_id=t.user.id,
                         event_type=TicketEventTypeEnum.comment, body=texto))
    t.db.commit()
    audit(t.db, None, "ticket.comentar", actor=t.user, object_type="ticket",
          object_id=ticket.id, meta="via=whatsapp")
    t.fila.object_type, t.fila.object_id = "ticket", ticket.id
    if _rol(t.user) == "owner":
        notificaciones.notificar_comentario(t.db, ticket, texto, t.user.id)
        t.texto(f"Listo, tu comentario quedó en el reporte {ticket.public_ref}.", kind="confirmacion")
    else:
        t.texto(f"Listo, lo añadí a tu reporte {ticket.public_ref}.", kind="confirmacion")


def _enviar_mensaje(t: Turno, destinatario: User, texto: str,
                    property_id: Optional[int]) -> Message:
    from .. import notificaciones
    from ..security import audit

    m = Message(sender_user_id=t.user.id, recipient_user_id=destinatario.id,
                property_id=property_id, body=texto.strip()[:4000])
    t.db.add(m)
    t.db.commit()
    t.db.refresh(m)
    audit(t.db, None, "message.sent", actor=t.user, object_type="user",
          object_id=destinatario.id, meta="via=whatsapp")
    t.fila.object_type, t.fila.object_id = "message", m.id
    notificaciones.notificar_mensaje(t.db, m)
    return m


T_FOLIO_NO_ENCONTRADO = "No encontré el reporte {ref} entre los tuyos. Revisa el folio."
T_CITA_NO_RECONOCIDA = ("No reconozco el mensaje que citaste. Desliza uno de los avisos de "
                        "reportes o mensajes y escribe tu respuesta.")


def _responder_cita(t: Turno) -> bool:
    """Respuesta deslizando un aviso. `True` si se atendió como tal."""
    out = _aviso_citado(t)
    if out is None:
        return False
    texto = t.entrada.texto.strip()
    if out.object_type == "ticket":
        ticket = scoped_tickets(t.db, t.user).filter(MaintenanceTicket.id == out.object_id).first()
        if ticket is None:
            t.texto("Ese reporte ya no está disponible para ti.", kind="confirmacion")
            return True
        _comentar(t, ticket, texto)
        return True
    if out.object_type == "message":
        original = t.db.get(Message, out.object_id)
        if original is None or original.recipient_user_id != t.user.id:
            return False
        if _rol(t.user) == "owner":
            # El remitente original tiene que seguir dentro de su alcance:
            # un inquilino que ya no vive en sus casas no recibe respuesta.
            destinatario = scoped_users(t.db, t.user).filter(
                User.id == original.sender_user_id).first()
        else:
            # Para el inquilino, el destinatario es SIEMPRE el propietario de
            # su arrendamiento activo, como en la bandeja web.
            lease = _arrendamiento(t)
            destinatario = owner_of_property(t.db, lease.property_id) if lease else None
            if destinatario is not None and destinatario.id != original.sender_user_id:
                destinatario = None
        if destinatario is None:
            t.texto("Esa conversación ya no está disponible.", kind="confirmacion")
            return True
        _enviar_mensaje(t, destinatario, texto, original.property_id)
        t.texto(f"Listo, se lo envié a {destinatario.name}.", kind="confirmacion")
        return True
    return False


# --- Propietario -------------------------------------------------------------


def _propietario(t: Turno) -> None:
    e = t.entrada
    if e.tipo in TIPOS_NO_SOPORTADOS:
        t.texto(T_NO_SOPORTADO, kind="no_soportado")
        return
    # D-037: el propietario no reporta problemas por aquí, así que ningún
    # archivo suyo tiene a dónde ir. No se descarga ni se guarda.
    if e.tipo in ("image", "document"):
        _documento_no_se_recibe(t)
        return
    if e.boton_id and e.boton_id.startswith("d_"):
        # Botón de un mensaje anterior a D-037 («Guardar documento»).
        _menu(t, "Esa opción ya no está vigente. Los documentos no se reciben por aquí: "
                 + _donde_documentos(t))
        return

    if e.contexto_id and e.texto.strip() and not e.boton_id:
        if _responder_cita(t):
            return
        t.texto(T_CITA_NO_RECONOCIDA, kind="ayuda")
        return

    m = FOLIO_RE.match(e.texto or "")
    if m and not e.boton_id:
        ref, texto = m.group(1).upper(), m.group(2).strip()
        ticket = scoped_tickets(t.db, t.user).filter(MaintenanceTicket.public_ref == ref).first()
        # Ajeno o inexistente: el mismo texto, palabra por palabra.
        if ticket is None:
            t.texto(T_FOLIO_NO_ENCONTRADO.format(ref=ref), kind="confirmacion")
            return
        if not texto:
            t.texto(f"Escribe el folio seguido de tu comentario, por ejemplo: {ref} Mañana va el "
                    "plomero.", kind="ayuda")
            return
        _comentar(t, ticket, texto)
        return

    orden = e.boton_id or _norm(e.texto)
    if orden in (B_PENDIENTES[0], "pendientes", "1"):
        _pendientes(t)
    elif orden in (B_AYUDA[0], "ayuda", "2"):
        t.botones(
            "Cómo funciona:\n"
            "- Te aviso aquí de cada reporte nuevo, emergencia o mensaje de tus inquilinos.\n"
            "- Para responder, desliza el aviso y escribe: tu respuesta queda en la plataforma.\n"
            "- También puedes escribir el folio y tu texto, por ejemplo: "
            "TCK-2026-0012 Mañana va el plomero.\n"
            "- BAJA desvincula este teléfono.", MENU_PROPIETARIO, kind="ayuda")
    elif orden in PALABRAS_MENU or orden in PALABRAS_CANCELAR or not orden:
        _menu(t)
    else:
        _menu(t, "Para responder a un aviso, deslízalo y escribe tu respuesta. También puedes "
                 "escribir el folio y tu texto, por ejemplo: TCK-2026-0012 Mañana va el plomero.")


def _pendientes(t: Turno) -> None:
    abiertos = (scoped_tickets(t.db, t.user)
                .filter(MaintenanceTicket.status != TicketStatusEnum.resolved)
                .order_by(MaintenanceTicket.id.desc()).limit(10).all())
    if not abiertos:
        t.botones("No tienes reportes abiertos.", MENU_PROPIETARIO, kind="pendientes")
        return
    from ..tablero import etiqueta

    # Emergencias arriba: es lo primero que tiene que ver.
    abiertos.sort(key=lambda x: x.priority != TicketPriorityEnum.emergencia)
    lineas = []
    for tk in abiertos:
        prop = t.db.get(Property, tk.property_id)
        marca = "EMERGENCIA · " if tk.priority == TicketPriorityEnum.emergencia else ""
        lineas.append(f"{marca}{tk.public_ref} · {prop.title if prop else '—'} · "
                      f"{tk.title[:40]} · {etiqueta(tk.status)}")
    t.botones("Tus reportes abiertos:\n" + "\n".join(lineas), MENU_PROPIETARIO, kind="pendientes")


# --- Inquilino ---------------------------------------------------------------


def _arrendamiento(t: Turno) -> Optional[Lease]:
    """Arrendamiento ACTIVO del inquilino: el mismo criterio que los avisos."""
    return active_lease_of(t.db, t.user)


def _inquilino(t: Turno) -> None:
    e = t.entrada
    orden = e.boton_id or _norm(e.texto)

    if e.contexto_id and e.texto.strip() and not e.boton_id and e.tipo == "text":
        if _responder_cita(t):
            return

    # Tras una emergencia el ticket YA existe y el propietario YA fue
    # avisado: «cancelar» o «menú» no pueden decir que quedó sin enviar.
    if t.estado == EMERGENCIA and (orden in PALABRAS_CANCELAR or orden == B_CANCELAR[0]
                                   or orden in ("menu", "menú", "inicio")):
        _cerrar_emergencia(t)
        return

    # Botones y palabras que valen en cualquier punto de la conversación.
    if orden in PALABRAS_CANCELAR or orden == B_CANCELAR[0]:
        en_curso = t.estado != MENU
        _descartar_fotos(t.datos)
        t.guardar(MENU, {})
        _menu(t, "Listo, lo dejé sin enviar. ¿Algo más?" if en_curso else None)
        return
    if orden in ("menu", "menú", "inicio"):
        _descartar_fotos(t.datos)
        t.guardar(MENU, {})
        _menu(t)
        return
    if orden == B_REPORTAR[0] or (t.estado == MENU and orden in ("1", "reportar",
                                                               "reportar problema",
                                                               "reportar un problema")):
        _iniciar_reporte(t)
        return
    if t.estado == MENU and not e.boton_id and e.tipo == "text":
        # «reportar: se cayó el zoclo» — el atajo con contenido detrás arranca
        # el reporte con ese contenido, sin el atajo delante.
        resto = _quitar_atajo_reportar(e.texto)
        if resto is not None:
            e.texto = resto
            _iniciar_reporte(t)
            return
    if orden == B_TICKETS[0] or (t.estado == MENU and orden in ("2", "mis tickets", "tickets")):
        _mis_tickets(t)
        return
    if orden == B_MENSAJE[0] or (t.estado == MENU and orden in ("3", "propietario", "dueño")):
        _iniciar_mensaje(t)
        return

    if e.tipo in TIPOS_NO_SOPORTADOS:
        t.texto(T_NO_SOPORTADO, kind="no_soportado")
        return

    estado = t.estado
    if e.tipo == "document":
        # D-037: ni dentro ni fuera de un reporte se guarda un documento. Un
        # reporte en curso sigue donde iba.
        _documento_no_se_recibe(t, en_reporte=estado in ESTADOS_REPORTE)
        return
    if e.tipo == "image" and estado in ESTADOS_REPORTE:
        # Una foto dentro de un reporte sí se recibe. Si esta persona nunca
        # vio el aviso (vinculada antes de D-037 y sin que se le pidieran
        # fotos todavía), va en la respuesta a esta misma foto.
        _pedir_aviso_privacidad(t)

    if estado == R_QUE:
        _paso_que(t)
    elif estado == R_DONDE:
        _paso_donde(t)
    elif estado == R_FOTOS:
        _paso_fotos(t)
    elif estado == R_IA:
        _paso_ia(t)
    elif estado == R_CONFIRMAR:
        _paso_confirmar(t)
    elif estado == EMERGENCIA:
        _paso_emergencia(t)
    elif estado == M_ESCRIBIR:
        _paso_mensaje(t)
    else:
        _desde_menu(t)


_ATAJO_REPORTAR_RE = re.compile(r"^\s*(reportar(?:\s+(?:un\s+)?problema)?|1)\s*[:,.\-]?\s+(.+)$",
                                re.IGNORECASE | re.DOTALL)


def _quitar_atajo_reportar(texto: str):
    """El contenido tras un «reportar …» inicial, o `None` si no lo hay."""
    m = _ATAJO_REPORTAR_RE.match(texto or "")
    return m.group(2).strip() if m and m.group(2).strip() else None


def _desde_menu(t: Turno) -> None:
    """Texto o foto sin haber elegido opción.

    Una foto, o un texto que delata una emergencia, se toman como el inicio
    de un reporte: obligar a alguien con humo en la cocina a tocar primero
    «Reportar problema» sería poner el menú por delante de su seguridad.
    """
    e = t.entrada
    if e.tipo == "image":
        # Si el pie de foto ya delata una emergencia no se pregunta nada: la
        # seguridad va antes que cualquier aviso, y la foto entra al reporte.
        if _emergencia_en_palabras(e.texto):
            _iniciar_reporte(t)
            return
        # D-037: fuera de un reporte la foto NO se guarda (puede ser una INE
        # o un recibo). Se ofrece empezar un reporte, donde sí se recibe.
        _foto_fuera_de_reporte(t)
        return
    if _emergencia_en_palabras(e.texto):
        _iniciar_reporte(t)
        return
    if e.boton_id:
        _menu(t, "Esa opción ya no está vigente. ¿En qué te ayudo?")
        return
    _menu(t)


def _emergencia_en_palabras(texto: str) -> bool:
    """Como la red de emergencias, pero por palabra completa.

    Solo decide si un texto suelto en el menú ARRANCA un reporte. La red de
    `ai_agent` busca subcadenas («gas» dentro de «gasto»), lo cual es
    correcto dentro de un reporte —ahí sobra precaución—, pero en el menú
    convertiría un «¿y el gasto de mantenimiento?» en un ticket de emergencia
    y un aviso alarmante al propietario. Una vez dentro del reporte se aplica
    la red original sin cambios.
    """
    bajo = (texto or "").lower()
    return any(re.search(rf"\b{re.escape(k)}\b", bajo) for k in ai_agent.EMERGENCY_KEYWORDS)


def _mis_tickets(t: Turno) -> None:
    from ..tablero import etiqueta

    abiertos = (scoped_tickets(t.db, t.user)
                .filter(MaintenanceTicket.status != TicketStatusEnum.resolved)
                .order_by(MaintenanceTicket.id.desc()).limit(5).all())
    # Un botón del menú pulsado a media conversación la abandona: lo apartado
    # (fotos de un reporte, un documento) se borra igual que al cancelar.
    _descartar_fotos(t.datos)
    t.guardar(MENU, {})
    if not abiertos:
        t.botones("No tienes reportes abiertos.", MENU_INQUILINO, kind="mis_tickets")
        return
    lineas = [f"{tk.public_ref} · {tk.title[:40]} · {etiqueta(tk.status)}" for tk in abiertos]
    t.botones("Tus reportes abiertos:\n" + "\n".join(lineas), MENU_INQUILINO, kind="mis_tickets")


def _iniciar_mensaje(t: Turno) -> None:
    # Igual que en «Mis tickets»: lo apartado en el flujo anterior se borra.
    _descartar_fotos(t.datos)
    lease = _arrendamiento(t)
    owner = owner_of_property(t.db, lease.property_id) if lease else None
    if owner is None:
        t.guardar(MENU, {})
        t.texto(T_SIN_ARRENDAMIENTO, kind="sin_arrendamiento")
        return
    t.guardar(M_ESCRIBIR, {"lease_id": lease.id})
    t.texto("Escribe tu mensaje y se lo envío a tu propietario tal cual. Si cambias de idea, "
            "escribe CANCELAR.", kind="pregunta")


def _paso_mensaje(t: Turno) -> None:
    e = t.entrada
    if e.tipo != "text" or not e.texto.strip():
        # Una foto aquí no se guarda (D-037): no es parte de un reporte.
        extra = ("" if e.tipo != "image" else
                 " No guardé la foto; si es un documento, " + _donde_documentos(t))
        t.texto("Por ahora los mensajes al propietario solo pueden ser de texto. Escríbelo, por "
                "favor, o escribe CANCELAR." + extra, kind="pregunta")
        return
    lease = _arrendamiento(t)
    owner = owner_of_property(t.db, lease.property_id) if lease else None
    if owner is None:
        t.guardar(MENU, {})
        t.texto(T_SIN_ARRENDAMIENTO, kind="sin_arrendamiento")
        return
    _enviar_mensaje(t, owner, e.texto, lease.property_id)
    t.guardar(MENU, {})
    t.botones("Listo, se lo envié a tu propietario. También lo verá en la plataforma.",
              MENU_INQUILINO, kind="confirmacion")


# --- Reporte: fotos en espera -----------------------------------------------
#
# Antes de que exista el ticket, las fotos no tienen carpeta de ticket. Se
# guardan YA re-codificadas (sin EXIF ni GPS) en una carpeta de espera: el
# archivo original con las coordenadas de la casa nunca toca el disco.


def _carpeta_espera() -> str:
    from .. import uploads

    ruta = os.path.join(uploads.UPLOAD_DIR, "whatsapp-pendientes")
    os.makedirs(ruta, exist_ok=True)
    return ruta


#: Una foto en espera de más de un día pertenece a un reporte abandonado:
#: la conversación caduca a los 30 minutos y nadie va a volver por ella.
_ESPERA_MAX_S = 24 * 3600


def _purgar_espera_vieja() -> None:
    """Borra fotos en espera abandonadas. Barato: corre al apartar una nueva.

    Sin esto, quien manda una foto y nunca vuelve a escribir dejaría la foto
    de su casa en el disco para siempre, sin ticket que la justifique.
    """
    import time

    carpeta = _carpeta_espera()
    limite = time.time() - _ESPERA_MAX_S
    for nombre in os.listdir(carpeta):
        ruta = os.path.join(carpeta, nombre)
        try:
            if os.path.getmtime(ruta) < limite:
                os.remove(ruta)
        except OSError:
            pass


#: Marca que deja la purga en una conversación que cerró por inactividad.
MARCA_CADUCADA = "_caducada"

#: La purga oportunista corre como mucho una vez por minuto: cada webhook la
#: intenta, y con un lote de mensajes no tiene sentido recorrer la carpeta
#: diez veces seguidas.
PURGA_CADA_S = 60
_ULTIMA_PURGA = {"t": 0.0}


def purgar_abandonadas(db, forzar: bool = False) -> int:
    """Cierra conversaciones caducadas y borra lo que dejaron en espera.

    Sin esto, la caducidad de 30 minutos solo se aplicaba cuando ESE mismo
    teléfono volvía a escribir, y la carpeta de espera solo se purgaba al
    apartar otra foto: quien empezaba un reporte con fotos y nunca volvía las
    dejaba en disco para siempre. (Desde D-037 solo hay fotos de reportes en
    espera; `archivo` se sigue leyendo por las conversaciones de antes.)
    Corre al arrancar (`main.on_startup`) y, como mucho una vez por minuto,
    en cada webhook. Nunca lanza: es limpieza, no puede
    tumbar la atención de un mensaje.

    Borra un archivo en espera si:
    - pertenece a una conversación caducada (se cierra aquí mismo), o
    - nadie lo referencia y tiene más de 30 minutos (huérfano de un camino
      que no lo limpió), o
    - tiene más de un día, pase lo que pase.

    Devuelve cuántos archivos borró.
    """
    import time

    ahora_s = time.time()
    if not forzar and ahora_s - _ULTIMA_PURGA["t"] < PURGA_CADA_S:
        return 0
    _ULTIMA_PURGA["t"] = ahora_s
    try:
        limite = _ahora() - timedelta(minutes=CADUCIDAD_MIN)
        vivas = set()
        for conv in (db.query(WhatsAppConversation)
                     .filter(WhatsAppConversation.state != MENU).all()):
            try:
                datos = json.loads(conv.data or "{}")
            except ValueError:
                datos = {}
            if conv.updated_at is not None and conv.updated_at < limite:
                _descartar_fotos(datos)
                conv.state = MENU
                conv.data = json.dumps({MARCA_CADUCADA: 1})
                continue
            vivas.update(os.path.basename(str(n)) for n in (datos.get("fotos") or []))
            if datos.get("archivo"):
                vivas.add(os.path.basename(str(datos["archivo"])))
        db.commit()

        borrados = 0
        carpeta = _carpeta_espera()
        huerfano_s = ahora_s - CADUCIDAD_MIN * 60
        viejo_s = ahora_s - _ESPERA_MAX_S
        for nombre in os.listdir(carpeta):
            ruta = os.path.join(carpeta, nombre)
            try:
                mtime = os.path.getmtime(ruta)
                if mtime < viejo_s or (nombre not in vivas and mtime < huerfano_s):
                    os.remove(ruta)
                    borrados += 1
            except OSError:
                pass
        return borrados
    except Exception:  # noqa: BLE001
        log.exception("Purga de conversaciones de WhatsApp fallida")
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return 0


def _guardar_foto_en_espera(t: Turno, datos: dict) -> Optional[str]:
    """Descarga, valida y aparta una foto. Devuelve un texto de error o `None`."""
    from fastapi import HTTPException

    from .. import uploads

    fotos = datos.setdefault("fotos", [])
    if len(fotos) >= uploads.MAX_PHOTOS_PER_TICKET:
        return f"Ya tengo {uploads.MAX_PHOTOS_PER_TICKET} fotos, que es el máximo por reporte."
    try:
        crudo, _mime = cliente.descargar_media(t.entrada.media_id or "",
                                              telefono=t.entrada.telefono)
        limpio, _w, _h = uploads.recodificar_foto(crudo)
    except cliente.MediaNoDisponible:
        return "No pude recibir esa foto. ¿Me la mandas otra vez?"
    except HTTPException as exc:
        return f"No pude usar esa foto: {exc.detail}"
    _purgar_espera_vieja()
    nombre = f"{uuid.uuid4().hex}.jpg"
    with open(os.path.join(_carpeta_espera(), nombre), "wb") as fh:
        fh.write(limpio)
    fotos.append(nombre)
    return None


def _fotos_en_espera(datos: dict) -> List[bytes]:
    salida = []
    for nombre in datos.get("fotos") or []:
        ruta = os.path.join(_carpeta_espera(), os.path.basename(nombre))
        if os.path.exists(ruta):
            with open(ruta, "rb") as fh:
                salida.append(fh.read())
    return salida


def _descartar_fotos(datos: dict) -> None:
    """Borra las fotos en espera de un reporte que no llegó a crearse.

    No son un registro: el ticket nunca nació. Lo llaman cancelar, «menú», la
    caducidad y el cambio de dueño del teléfono. `archivo` es el documento que
    apartaba el flujo retirado por D-037: ya no se escribe, pero una
    conversación que quedó a medias ese día aún puede traerlo.
    """
    nombres = list((datos or {}).get("fotos") or [])
    if (datos or {}).get("archivo"):
        nombres.append(datos["archivo"])
    for nombre in nombres:
        try:
            os.remove(os.path.join(_carpeta_espera(), os.path.basename(str(nombre))))
        except OSError:
            pass


# --- Reporte: arranque y pasos guiados ---------------------------------------


def _usa_ia(t: Turno, lease: Lease) -> bool:
    """IA solo con el derecho del plan, llave configurada y presupuesto.

    El plan se mira en la cuenta de la CASA: quien contrata es el
    propietario. Si la casa aún no tiene cuenta, se usa la del inquilino,
    que es la de su casero (`cuentas.asegurar_cuenta_de_usuario`).
    """
    from .. import cuentas, plans
    from ..models import Account

    if not ia_permitida_en_modo():
        return False
    prop = t.db.get(Property, lease.property_id)
    cuenta = t.db.get(Account, prop.account_id) if prop and prop.account_id else None
    if cuenta is None:
        cuenta = cuentas.cuenta_de(t.db, t.user)
    return (plans.tiene_derecho(cuenta, plans.AGENTE_MENSAJERIA)
            and ai_agent.is_configured() and not ai_agent.budget_exhausted(t.db))


def ia_permitida_en_modo() -> bool:
    """En simulación el bot NO llama a Anthropic salvo opt-in explícito.

    «Sin red en simulación» tiene que valer para todo tercero, no solo para
    Meta: si alguien deja `ANTHROPIC_API_KEY` en la máquina de pruebas, el
    simulador de una cuenta «+» no debe empezar a gastar ni a mandar textos
    afuera como efecto secundario. Para probar la IA en simulación a
    propósito: `WHATSAPP_MOCK_ALLOW_AI=1`. Apagado, el plan «+» usa el flujo
    guiado, igual que cuando no hay llave.
    """
    if not is_mock():
        return True
    return os.environ.get("WHATSAPP_MOCK_ALLOW_AI", "").strip() == "1"


def _iniciar_reporte(t: Turno) -> None:
    lease = _arrendamiento(t)
    if lease is None:
        t.guardar(MENU, {})
        t.texto(T_SIN_ARRENDAMIENTO, kind="sin_arrendamiento")
        return
    _descartar_fotos(t.datos)
    # D-037: quien nunca vio el aviso de privacidad lo recibe en la primera
    # pregunta del reporte, antes de que se le pidan fotos. En una emergencia
    # va después de los pasos de seguridad y del folio (`_emergencia`).
    _pedir_aviso_privacidad(t)
    datos = {"lease_id": lease.id, "fotos": []}
    e = t.entrada
    trae_contenido = e.tipo == "image" or (bool(e.texto.strip()) and not e.boton_id
                                           and _norm(e.texto) not in ATAJOS_INQUILINO)
    if _usa_ia(t, lease):
        datos["ia"] = []
        t.guardar(R_IA, datos)
        if trae_contenido:
            _paso_ia(t)
        else:
            t.texto(T_IA_INICIO, kind="pregunta")
        return
    t.guardar(R_QUE, datos)
    if trae_contenido:
        _paso_que(t)
    else:
        t.texto(T_PREGUNTA_QUE, kind="pregunta")


def _es_emergencia(*textos: str) -> bool:
    return bool(ai_agent.apply_emergency_safety_net(" ".join(x or "" for x in textos), {})
                .get("is_emergency"))


def _paso_que(t: Turno) -> None:
    e, datos = t.entrada, t.datos
    if e.tipo == "image":
        error = _guardar_foto_en_espera(t, datos)
        if error:
            t.guardar(R_QUE, datos)
            t.texto(error, kind="pregunta")
            return
        if not e.texto.strip():
            t.guardar(R_QUE, datos)
            t.texto("Recibí la foto. Ahora cuéntame en pocas palabras qué pasa.", kind="pregunta")
            return
    texto = e.texto.strip()
    if not texto:
        t.texto(T_PREGUNTA_QUE, kind="pregunta")
        return
    datos["descripcion"] = texto[:2000]
    if _es_emergencia(texto):
        t.guardar(R_QUE, datos)
        _emergencia(t, datos)
        return
    t.guardar(R_DONDE, datos)
    t.texto(T_PREGUNTA_DONDE, kind="pregunta")


def _paso_donde(t: Turno) -> None:
    from .. import uploads

    e, datos = t.entrada, t.datos
    if e.tipo == "image":
        error = _guardar_foto_en_espera(t, datos)
        t.guardar(R_DONDE, datos)
        t.texto((error + " " if error else "Foto recibida. ") + "¿En qué parte de la casa es?",
                kind="pregunta")
        return
    texto = e.texto.strip()
    if not texto:
        t.texto(T_PREGUNTA_DONDE, kind="pregunta")
        return
    datos["lugar"] = texto[:120]
    if _es_emergencia(datos.get("descripcion"), texto):
        t.guardar(R_DONDE, datos)
        _emergencia(t, datos)
        return
    t.guardar(R_FOTOS, datos)
    t.texto(T_PREGUNTA_FOTOS.format(max=uploads.MAX_PHOTOS_PER_TICKET), kind="pregunta")


def _paso_fotos(t: Turno) -> None:
    from .. import uploads

    e, datos = t.entrada, t.datos
    if e.tipo == "image":
        error = _guardar_foto_en_espera(t, datos)
        t.guardar(R_FOTOS, datos)
        if error:
            t.texto(error + " Cuando termines, escribe LISTO.", kind="pregunta")
        else:
            t.texto(f"Foto recibida ({len(datos['fotos'])}/{uploads.MAX_PHOTOS_PER_TICKET}). "
                    "Manda otra o escribe LISTO.", kind="pregunta")
        return
    texto = e.texto.strip()
    if _norm(texto) in PALABRAS_LISTO:
        datos["borrador"] = _borrador_guiado(datos)
        t.guardar(R_CONFIRMAR, datos)
        _mostrar_resumen(t, datos)
        return
    if texto:
        # Un detalle de más se suma a la descripción en vez de perderse.
        datos["descripcion"] = (datos.get("descripcion", "") + "\n" + texto)[:2000]
        if _es_emergencia(datos["descripcion"]):
            t.guardar(R_FOTOS, datos)
            _emergencia(t, datos)
            return
        t.guardar(R_FOTOS, datos)
        t.texto("Lo añadí al reporte. Manda fotos o escribe LISTO.", kind="pregunta")
        return
    t.texto("Manda fotos o escribe LISTO.", kind="pregunta")


#: Pistas para sugerir categoría en el flujo guiado. Solo orientan al
#: propietario: si no coincide nada, queda «otro» y él la corrige.
_PISTAS_CATEGORIA = (
    ("plomeria", ("agua", "fuga", "gotea", "goteo", "llave", "tubo", "tubería", "baño",
                  "wc", "excusado", "inodoro", "drenaje", "regadera", "boiler", "calentador")),
    ("electrico", ("luz", "contacto", "enchufe", "apagador", "foco", "cable", "corto",
                   "chispa", "electric", "breaker", "pastilla")),
    ("electrodomestico", ("refri", "refrigerador", "lavadora", "secadora", "estufa", "horno",
                          "microondas", "aire acondicionado", "minisplit", "clima")),
    ("plagas", ("cucaracha", "hormiga", "plaga", "ratón", "raton", "rata", "termita", "chinche")),
    ("estructural", ("grieta", "techo", "pared", "humedad", "puerta", "ventana", "piso",
                     "filtración", "filtracion")),
)


def _categoria_sugerida(texto: str) -> str:
    bajo = (texto or "").lower()
    for cat, pistas in _PISTAS_CATEGORIA:
        if any(p in bajo for p in pistas):
            return cat
    return "otro"


def _titulo_de(texto: str) -> str:
    primera = re.split(r"[.\n]", (texto or "").strip(), maxsplit=1)[0].strip()
    primera = primera or (texto or "").strip() or "Reporte por WhatsApp"
    return primera if len(primera) <= 80 else primera[:79] + "…"


def _borrador_guiado(datos: dict) -> dict:
    desc = datos.get("descripcion", "")
    return {"title": _titulo_de(desc), "description": desc,
            "category": _categoria_sugerida(desc + " " + datos.get("lugar", "")),
            "priority": "media", "location_in_unit": datos.get("lugar", "")}


def _mostrar_resumen(t: Turno, datos: dict) -> None:
    b = datos["borrador"]
    n = len(datos.get("fotos") or [])
    partes = ["Esto es lo que voy a enviar a tu propietario:", "", b["title"]]
    if b.get("description") and b["description"] != b["title"]:
        partes.append(b["description"][:500])
    if b.get("location_in_unit"):
        partes.append(f"Lugar: {b['location_in_unit']}")
    partes.append(f"Fotos: {n}")
    partes += ["", "¿Lo creo?"]
    t.botones("\n".join(partes), [B_CREAR, B_CANCELAR], kind="resumen")


def _paso_confirmar(t: Turno) -> None:
    e, datos = t.entrada, t.datos
    orden = e.boton_id or _norm(e.texto)
    if orden == B_CREAR[0] or orden in PALABRAS_SI:
        _crear(t, datos, emergencia=False)
        return
    if orden == "no":
        _descartar_fotos(datos)
        t.guardar(MENU, {})
        _menu(t, "Listo, lo dejé sin enviar. ¿Algo más?")
        return
    texto = e.texto.strip() if e.tipo == "text" else ""
    if texto:
        # Un detalle escrito en el resumen se suma al reporte, y pasa por la
        # red de emergencias como cualquier otro texto: «ahora sale humo»
        # no puede acabar en un ticket de prioridad media.
        b = datos.setdefault("borrador", _borrador_guiado(datos))
        b["description"] = ((b.get("description") or "") + "\n" + texto)[:2000]
        datos["descripcion"] = ((datos.get("descripcion") or "") + "\n" + texto)[:2000]
        if _es_emergencia(b["description"], b.get("title"), b.get("location_in_unit")):
            b["priority"] = "emergencia"
            t.guardar(R_CONFIRMAR, datos)
            _emergencia(t, datos)
            return
        t.guardar(R_CONFIRMAR, datos)
        t.avisos.append("Lo añadí al reporte.")
        _mostrar_resumen(t, datos)
        return
    if e.tipo == "image":
        error = _guardar_foto_en_espera(t, datos)
        t.guardar(R_CONFIRMAR, datos)
        if error:
            t.avisos.append(error)
        _mostrar_resumen(t, datos)
        return
    _mostrar_resumen(t, datos)


def _crear(t: Turno, datos: dict, emergencia: bool) -> Optional[MaintenanceTicket]:
    from ..tickets_servicio import crear_ticket

    # El arrendamiento se vuelve a comprobar al crear: pudo terminar entre el
    # primer mensaje y la confirmación.
    lease = (scoped_leases(t.db, t.user)
             .filter(Lease.id == datos.get("lease_id"),
                     Lease.status == LeaseStatusEnum.active).first())
    if lease is None:
        _descartar_fotos(datos)
        t.guardar(MENU, {})
        t.texto(T_SIN_ARRENDAMIENTO, kind="sin_arrendamiento")
        return None
    b = datos.get("borrador") or _borrador_guiado(datos)
    fotos = [(f, "whatsapp.jpg") for f in _fotos_en_espera(datos)]
    ticket = crear_ticket(
        t.db, reporter=t.user, lease=lease,
        title=b.get("title") or "Reporte por WhatsApp",
        description=b.get("description") or "",
        category=b.get("category") or "otro",
        priority="emergencia" if emergencia else (b.get("priority") or "media"),
        location_in_unit=b.get("location_in_unit") or "",
        source=TicketSourceEnum.whatsapp,
        fotos_bytes=fotos,
        ai_summary=b.get("ai_summary"), ai_confidence=b.get("ai_confidence"),
        request=None,
    )
    _descartar_fotos(datos)
    t.fila.object_type, t.fila.object_id = "ticket", ticket.id
    if emergencia:
        t.guardar(EMERGENCIA, {"ticket_id": ticket.id})
    else:
        t.guardar(MENU, {})
        t.texto(f"Listo, tu reporte quedó registrado con el folio {ticket.public_ref} y ya "
                "avisé a tu propietario. Te escribo por aquí cuando haya novedades. "
                "Escribe MENÚ cuando necesites algo más.", kind="confirmacion")
    return ticket


def _emergencia(t: Turno, datos: dict) -> None:
    """Pasos de seguridad y aviso inmediato al propietario.

    El ticket se crea YA, con lo que haya (ver la nota del encabezado). El
    aviso al propietario sale desde `crear_ticket` con la plantilla de
    emergencia, antes de que la persona termine de contar nada más.
    """
    # Primero lo que la persona tiene que HACER, antes de cualquier cosa que
    # pueda tardar (el aviso a Meta) o fallar (crear el ticket). Si algo
    # revienta después, los pasos de seguridad ya salieron.
    t.texto(T_SEGURIDAD, kind="seguridad")
    if not datos.get("borrador"):
        datos["borrador"] = _borrador_guiado(datos)
    ticket = _crear(t, datos, emergencia=True)
    if ticket is None:
        return
    t.texto(T_EMERGENCIA_REGISTRADA.format(ref=ticket.public_ref), kind="seguridad")
    # D-037: la emergencia no espera al aviso de privacidad. Si tocaba
    # mostrarlo, sale ahora, después de la seguridad y del folio.
    _enviar_aviso_pendiente(t)


def _cerrar_emergencia(t: Turno) -> None:
    """Cierra la conversación de una emergencia sin fingir que se retiró."""
    ticket = scoped_tickets(t.db, t.user).filter(
        MaintenanceTicket.id == t.datos.get("ticket_id")).first()
    t.guardar(MENU, {})
    if ticket is None:
        _menu(t)
        return
    t.texto(T_EMERGENCIA_CERRADA.format(ref=ticket.public_ref), kind="confirmacion")


def _paso_emergencia(t: Turno) -> None:
    """Después de una emergencia: fotos y detalles van al ticket ya creado."""
    from .. import uploads

    e, datos = t.entrada, t.datos
    ticket = scoped_tickets(t.db, t.user).filter(
        MaintenanceTicket.id == datos.get("ticket_id")).first()
    if ticket is None:
        t.guardar(MENU, {})
        _menu(t)
        return
    if e.tipo == "image":
        ya = t.db.query(TicketPhoto).filter(TicketPhoto.ticket_id == ticket.id,
                                            TicketPhoto.phase == "report").count()
        if ya >= uploads.MAX_PHOTOS_PER_TICKET:
            t.texto("Ya tengo el máximo de fotos para este reporte. Escribe LISTO.", kind="pregunta")
            return
        from fastapi import HTTPException

        try:
            crudo, _mime = cliente.descargar_media(e.media_id or "", telefono=t.entrada.telefono)
            meta = uploads.save_ticket_photo_bytes(crudo, ticket.id, uploaded_by_user_id=t.user.id,
                                                   original_name="whatsapp.jpg")
        except cliente.MediaNoDisponible:
            t.texto("No pude recibir esa foto. ¿Me la mandas otra vez?", kind="pregunta")
            return
        except HTTPException as exc:
            t.texto(f"No pude usar esa foto: {exc.detail}", kind="pregunta")
            return
        t.db.add(TicketPhoto(ticket_id=ticket.id, **meta))
        t.db.add(TicketEvent(ticket_id=ticket.id, actor_user_id=t.user.id,
                             event_type=TicketEventTypeEnum.photo_added,
                             body="1 foto(s) adjuntada(s) por WhatsApp"))
        t.db.commit()
        t.guardar(EMERGENCIA, datos)
        t.texto(f"Foto añadida al reporte {ticket.public_ref}. Manda otra o escribe LISTO.",
                kind="pregunta")
        return
    texto = e.texto.strip()
    if _norm(texto) in PALABRAS_LISTO:
        t.guardar(MENU, {})
        t.texto(f"Gracias. Tu propietario ya tiene el reporte {ticket.public_ref}. Si la "
                "situación empeora, sal de la casa y llama al 911.", kind="confirmacion")
        return
    if texto:
        t.guardar(EMERGENCIA, datos)
        _comentar(t, ticket, texto)


# --- Reporte con el asistente de IA -----------------------------------------


def _caer_a_guiado(t: Turno, datos: dict) -> None:
    """El asistente no pudo atender: se sigue paso a paso sin perder lo dicho."""
    textos = [m["content"] for m in datos.get("ia") or [] if m.get("role") == "user"
              and isinstance(m.get("content"), str) and m["content"] != _TEXTO_SOLO_FOTO]
    datos.pop("ia", None)
    t.avisos.append(T_IA_CAIDA)
    if textos:
        datos["descripcion"] = "\n".join(textos)[:2000]
        t.guardar(R_DONDE, datos)
        t.texto(T_PREGUNTA_DONDE, kind="pregunta")
    else:
        t.guardar(R_QUE, datos)
        t.texto(T_PREGUNTA_QUE, kind="pregunta")


_TEXTO_SOLO_FOTO = "Te mando una foto del problema."


def _paso_ia(t: Turno) -> None:
    e, datos = t.entrada, t.datos
    historial = datos.setdefault("ia", [])

    texto = e.texto.strip()
    if e.tipo == "image":
        error = _guardar_foto_en_espera(t, datos)
        if error:
            t.guardar(R_IA, datos)
            t.texto(error, kind="pregunta")
            return
        texto = texto or _TEXTO_SOLO_FOTO
    if not texto:
        t.texto(T_IA_INICIO, kind="pregunta")
        return

    # La API alterna turnos; dos mensajes seguidos de la persona se unen.
    if historial and historial[-1]["role"] == "user":
        historial[-1]["content"] += "\n" + texto
    else:
        historial.append({"role": "user", "content": texto})

    dicho = " ".join(m["content"] for m in historial if m["role"] == "user")
    turnos = sum(1 for m in historial if m["role"] == "user")
    if _es_emergencia(dicho):
        datos["borrador"] = {"title": _titulo_de(dicho), "description": dicho[:2000],
                             "category": _categoria_sugerida(dicho), "priority": "emergencia",
                             "location_in_unit": ""}
        t.guardar(R_IA, datos)
        _emergencia(t, datos)
        return
    if turnos > ai_agent.MAX_TURNS:
        _caer_a_guiado(t, datos)
        return

    imagenes = [{"media_type": "image/jpeg", "data_b64": base64.b64encode(b).decode("ascii")}
                for b in _fotos_en_espera(datos)]
    try:
        res = ai_agent.draft_ticket(historial, images=imagenes or None, db=t.db)
    except ai_agent.AgentUnavailable:
        _caer_a_guiado(t, datos)
        return
    uso = res.pop("_usage", None)
    if uso:
        ai_agent.record_usage(t.db, t.user.id, None, uso)
    # Doble red (AI_TICKET_AGENT.md §6): el modelo puede elevar, nunca bajar.
    res = ai_agent.apply_emergency_safety_net(dicho, res)

    borrador = {
        "title": (res.get("title") or _titulo_de(dicho))[:200],
        "description": res.get("description") or dicho,
        "category": res.get("category") or "otro",
        "priority": res.get("priority") or "media",
        "location_in_unit": res.get("location_in_unit") or "",
        "ai_summary": (res.get("description") or "")[:2000] or None,
        "ai_confidence": res.get("confidence"),
    }
    if res.get("is_emergency"):
        datos["borrador"] = borrador
        t.guardar(R_IA, datos)
        _emergencia(t, datos)
        return
    if res.get("ready"):
        datos["borrador"] = borrador
        t.guardar(R_CONFIRMAR, datos)
        _mostrar_resumen(t, datos)
        return
    pregunta = (res.get("follow_up_question") or "").strip() or "¿Me das un poco más de detalle?"
    historial.append({"role": "assistant", "content": pregunta})
    t.guardar(R_IA, datos)
    t.texto(pregunta, kind="pregunta")


# --- D-037: documentos fuera de WhatsApp y aviso de privacidad ---------------


def _pedir_aviso_privacidad(t: Turno) -> None:
    """Deja el aviso de privacidad para el siguiente mensaje, si hace falta.

    Solo para inquilinos: son los únicos que mandan fotos (de un reporte). Se
    muestra una vez por vínculo y queda anotado cuándo
    (`whatsapp_links.privacy_notice_shown_at`); quien se vincula de nuevo lo
    vuelve a ver en la confirmación, porque es otro teléfono.
    """
    if _rol(t.user) != "tenant" or t.vinculo is None:
        return
    if getattr(t.vinculo, "privacy_notice_shown_at", None) is None:
        t.aviso_privacidad = True


def _enviar_aviso_pendiente(t: Turno) -> None:
    """Manda el aviso como mensaje propio, si quedó pendiente (emergencias)."""
    if not t.aviso_privacidad:
        return
    t.aviso_privacidad = False
    fila = cliente.enviar_texto(t.db, t.entrada.telefono, T_AVISO_PRIVACIDAD,
                                user_id=getattr(t.user, "id", None), kind="aviso_privacidad")
    # B4: se anota como mostrado solo si salió.
    if cliente.fue_enviado(fila):
        vinculo.marcar_aviso_privacidad(t.db, t.vinculo)


def url_publica_base() -> str:
    """`PUBLIC_BASE_URL` sin la barra final, o "" si no hay una utilizable.

    Solo se acepta http(s): es lo que se le escribe a una persona para que lo
    toque, y cualquier otra cosa sería un enlace roto o algo peor.
    """
    base = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    return base if re.match(r"^https?://[^\s/]+", base) else ""


def _donde_documentos(t: Turno) -> str:
    """Cómo subir un documento, como frase: con la URL completa si la
    plataforma tiene dirección pública configurada; si no, la ruta en palabras."""
    rol = "owner" if _rol(t.user) == "owner" else "tenant"
    base = url_publica_base()
    if base:
        return "súbelo en " + base + RUTA_DOCUMENTOS[rol]
    return "entra a la plataforma → Documentos y súbelo ahí."


def _documento_no_se_recibe(t: Turno, en_reporte: bool = False) -> None:
    """Un documento por WhatsApp: no se descarga, no se guarda, se dice dónde."""
    otra = "tu inquilino" if _rol(t.user) == "owner" else "tu propietario"
    texto = T_DOC_NO_SE_RECIBE.format(otra=otra, donde=_donde_documentos(t))
    t.fila.status = "documento_rechazado"
    if _rol(t.user) == "owner":
        t.botones(texto, MENU_PROPIETARIO, kind="documento_rechazado")
    elif en_reporte:
        t.texto(texto + "\n\n" + T_DOC_EN_REPORTE, kind="documento_rechazado")
    else:
        t.botones(texto, MENU_INQUILINO, kind="documento_rechazado")


def _foto_fuera_de_reporte(t: Turno) -> None:
    """Una foto del inquilino sin reporte en curso: no se guarda (D-037).

    Se ofrece «Reportar problema» (el primer botón del menú): si era un
    problema de la casa, la persona la vuelve a mandar dentro del reporte, ya
    con el aviso de privacidad a la vista.
    """
    t.fila.status = "foto_rechazada"
    t.guardar(MENU, {})
    t.botones(T_FOTO_FUERA.format(donde=_donde_documentos(t)), MENU_INQUILINO,
              kind="foto_rechazada")
