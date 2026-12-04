"""Subida de fotos de tickets — endurecida según SECURITY.md §6.

Las cargas de archivo son el vector de ataque más común en una aplicación como
esta. Los controles, en orden de importancia:

1. **Re-codificar siempre.** No se guarda nunca el archivo que llegó. Se abre
   con Pillow y se vuelve a escribir como JPEG. Eso destruye de un golpe los
   archivos políglota (un JPEG que también es HTML o PHP ejecutable), las
   cargas útiles escondidas en metadatos y **las coordenadas GPS del EXIF**
   — publicar dónde vive un inquilino es una fuga de datos personales.
2. **Validar por contenido, no por extensión.** El nombre y el `Content-Type`
   los controla quien sube el archivo; los bytes no mienten.
3. **Nombre aleatorio.** Nunca se usa el nombre recibido: evita el salto de
   directorios (`../../`) y las colisiones.
4. **Fuera del árbol web.** Los archivos viven en `platform/data/uploads/` y
   solo se sirven por una ruta que comprueba permisos.
"""
from __future__ import annotations

import hashlib
import io
import os
import uuid
from typing import Optional, Tuple

from fastapi import HTTPException, UploadFile
from PIL import Image

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _resolve_upload_dir() -> str:
    """Carpeta de archivos subidos, separada por modo igual que la base.

    `db.py` ya elige `platform-mock.db` o `platform.db` según `DATA_MODE`,
    pero los archivos iban todos al mismo sitio. Eso importa porque los ids de
    ticket **se repiten entre las dos bases**: el ticket 1 de pruebas y el
    ticket 1 real comparten carpeta, así que una foto de prueba podía
    aparecer en la ficha de un ticket real y la purga de pruebas no podía ser
    «borrar una carpeta».

    Un `UPLOAD_DIR` explícito siempre gana: es lo que usan las pruebas para
    trabajar sobre un directorio desechable.
    """
    explicito = os.environ.get("UPLOAD_DIR")
    if explicito:
        return explicito
    modo = os.environ.get("DATA_MODE", "mock").strip().lower()
    sufijo = "uploads" if modo == "live" else "uploads-mock"
    return os.path.join(PLATFORM_ROOT, "data", sufijo)


UPLOAD_DIR = _resolve_upload_dir()

MAX_BYTES = int(os.environ.get("UPLOAD_MAX_BYTES", str(8 * 1024 * 1024)))  # 8 MB
MAX_PHOTOS_PER_TICKET = int(os.environ.get("AI_MAX_PHOTOS_PER_TICKET", "5"))

#: Tamaño máximo del lado mayor. 1568 px es el límite útil de Claude Haiku 4.5
#: (AI_TICKET_AGENT.md §2): enviar más grande no mejora el análisis y sí cuesta
#: más tokens, así que reducir aquí ahorra dinero y espacio a la vez.
MAX_EDGE_PX = int(os.environ.get("UPLOAD_MAX_EDGE_PX", "1568"))

ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}

#: Tope contra bombas de descompresión: una imagen de pocos KB puede declarar
#: dimensiones enormes y agotar la memoria al abrirse. Se comprueba A MANO
#: contra `img.size` antes de decodificar (ver `abrir_imagen`): Pillow solo
#: lanza error al doble de este valor, y entre una y dos veces solo avisa y
#: decodifica igual —cientos de MB por petición en una máquina pequeña—.
MAX_PIXELES = int(os.environ.get("UPLOAD_MAX_PIXELS", "40000000"))
Image.MAX_IMAGE_PIXELS = MAX_PIXELES


def abrir_imagen(raw: bytes, mensaje_invalida: str) -> "Image.Image":
    """Abre, valida y decodifica una imagen sin exponerse a una bomba.

    La usan las fotos de los tickets y las imágenes del expediente. Orden:
    leer solo la cabecera, mirar las dimensiones, y SOLO entonces decodificar.
    Cualquier fallo es un 400 con un mensaje entendible, nunca un 500.
    """
    try:
        img = Image.open(io.BytesIO(raw))       # solo cabecera; no decodifica
        ancho, alto = img.size
        if ancho * alto > MAX_PIXELES:
            raise _DemasiadoGrande()
        img.verify()                            # detecta corrupción
        img = Image.open(io.BytesIO(raw))       # verify() la deja inutilizable
        img.load()
        return img
    except (_DemasiadoGrande, Image.DecompressionBombError):
        raise HTTPException(
            status_code=400,
            detail=(f"La imagen es demasiado grande (más de {MAX_PIXELES // 1_000_000} "
                    "megapíxeles). Mándala en una resolución menor."),
        )
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 — cualquier error al decodificar es un archivo malo
        raise HTTPException(status_code=400, detail=mensaje_invalida)


class _DemasiadoGrande(Exception):
    pass


def solo_pixeles(img: "Image.Image", con_transparencia: bool = False) -> "Image.Image":
    """Una imagen NUEVA con los píxeles y nada más.

    Re-guardar la misma imagen no basta: Pillow copia de `img.info` al
    guardar el XMP (donde muchos teléfonos ponen el GPS), el comentario y el
    perfil ICC, y `convert()` conserva `info`. Construida desde los bytes de
    los píxeles, la imagen no tiene de dónde heredar nada.
    """
    if img.mode not in ("RGB", "L") and not (con_transparencia and img.mode in ("RGBA", "LA")):
        transparente = con_transparencia and (
            img.mode in ("RGBA", "LA", "PA")
            or getattr(img, "has_transparency_data", False)
            or "transparency" in img.info)
        img = img.convert("RGBA" if transparente else "RGB")
    return Image.frombytes(img.mode, img.size, img.tobytes())


def _ticket_dir(ticket_id: int) -> str:
    return os.path.join(UPLOAD_DIR, "tickets", str(ticket_id))


def resolve_stored_path(stored_path: str) -> str:
    """Ruta absoluta de una foto, garantizando que no escapa del directorio.

    `stored_path` viene de la base de datos, pero se valida igualmente: si
    alguna vez se corrompiera o alguien lograra escribir ahí, esto impide leer
    archivos arbitrarios del servidor.
    """
    base = os.path.realpath(UPLOAD_DIR)
    full = os.path.realpath(os.path.join(base, stored_path))
    if not full.startswith(base + os.sep) and full != base:
        raise HTTPException(status_code=404, detail="Archivo no encontrado")
    return full


def recodificar_foto(raw: bytes) -> Tuple[bytes, int, int]:
    """Valida y re-codifica una imagen. Devuelve `(jpeg, ancho, alto)`.

    Es el corazón de este módulo y la usan los dos canales: el formulario web
    (a través de `save_ticket_photo`) y WhatsApp, cuyas fotos llegan como
    bytes descargados de Meta y no como `UploadFile`. Un solo camino de
    validación significa que endurecerlo endurece los dos.

    Lanza `HTTPException` con un mensaje entendible si el archivo no sirve; el
    inquilino debe poder corregir el problema sin ayuda técnica.
    """
    if not raw:
        raise HTTPException(status_code=400, detail="El archivo llegó vacío.")
    if len(raw) > MAX_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"La imagen supera el máximo de {MAX_BYTES // (1024*1024)} MB.",
        )

    # Validación por contenido: Pillow falla si los bytes no son una imagen,
    # sin importar cómo se llame el archivo ni qué Content-Type declare. Las
    # dimensiones se miran antes de decodificar (bombas de descompresión).
    img = abrir_imagen(raw, "El archivo no es una imagen válida (se aceptan JPG, PNG o WEBP).")

    if (img.format or "").upper() not in ALLOWED_FORMATS:
        raise HTTPException(status_code=400, detail="Formato no admitido. Usa JPG, PNG o WEBP.")

    # Re-codificación. `convert("RGB")` descarta transparencia y perfiles raros;
    # el resultado se escribe desde cero, así que NADA del archivo original
    # (incluido el EXIF con GPS) sobrevive.
    img = img.convert("RGB")
    img.thumbnail((MAX_EDGE_PX, MAX_EDGE_PX), Image.LANCZOS)
    # `convert` conserva `info` (XMP con GPS, comentario): solo los píxeles.
    img = solo_pixeles(img)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=82, optimize=True)
    return out.getvalue(), img.width, img.height


def save_ticket_photo_bytes(
    raw: bytes, ticket_id: int, uploaded_by_user_id: Optional[int] = None,
    original_name: Optional[str] = None,
) -> dict:
    """Valida, re-codifica y guarda una foto que llegó como bytes.

    Devuelve los datos para `TicketPhoto`. Misma validación, re-codificación
    y borrado de EXIF que el formulario web: ver `recodificar_foto`.
    """
    data, width, height = recodificar_foto(raw)

    directory = _ticket_dir(ticket_id)
    os.makedirs(directory, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.jpg"  # nombre aleatorio, jamás el recibido
    with open(os.path.join(directory, filename), "wb") as fh:
        fh.write(data)

    return {
        "stored_path": os.path.join("tickets", str(ticket_id), filename).replace("\\", "/"),
        "original_name": (original_name or "")[:200] or None,
        "content_type": "image/jpeg",
        "bytes": len(data),
        "width": width,
        "height": height,
        "sha256": hashlib.sha256(data).hexdigest(),
        "uploaded_by_user_id": uploaded_by_user_id,
        "exif_stripped": True,
    }


def save_ticket_photo(
    upload: UploadFile, ticket_id: int, uploaded_by_user_id: Optional[int] = None
) -> dict:
    """Valida, re-codifica y guarda una foto del formulario. Devuelve los datos para `TicketPhoto`.

    Se lee un byte más del tope para distinguir «justo en el límite» de
    «pasado»: sin leerlo, un archivo enorme se truncaría en silencio y se
    aceptaría como si fuera otro.
    """
    raw = upload.file.read(MAX_BYTES + 1)
    return save_ticket_photo_bytes(raw, ticket_id, uploaded_by_user_id=uploaded_by_user_id,
                                   original_name=upload.filename)


def read_photo_bytes(stored_path: str) -> Tuple[bytes, str]:
    """Lee una foto ya guardada. Solo la llaman rutas que ya verificaron permisos."""
    full = resolve_stored_path(stored_path)
    if not os.path.exists(full):
        raise HTTPException(status_code=404, detail="Archivo no encontrado")
    with open(full, "rb") as fh:
        return fh.read(), "image/jpeg"
