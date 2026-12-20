"""Utilidades compartidas: montos escritos a la chilena, respuestas de error
para formularios normales y AJAX, y procesamiento de fotos del celular."""
import base64
import re
from io import BytesIO

from flask import request, jsonify, flash, redirect
from PIL import Image, ImageOps

try:  # Fotos HEIC de iPhone
    from pillow_heif import register_heif_opener
    register_heif_opener()
except Exception:  # pragma: no cover
    pass

Image.MAX_IMAGE_PIXELS = 60_000_000  # protege la memoria ante imagenes gigantes


def es_ajax():
    return request.headers.get('X-Requested-With') == 'XMLHttpRequest'


def parse_monto(valor):
    """'2.500', '$2500', '2,500', ' 2500 ' -> 2500. Devuelve None si no es valido."""
    if valor is None:
        return None
    limpio = re.sub(r'[\s$.,]', '', str(valor))
    if limpio == '' or not re.fullmatch(r'-?\d+', limpio):
        return None
    try:
        return int(limpio)
    except ValueError:
        return None


def error_respuesta(mensaje, url_destino, status=400, categoria='danger'):
    if es_ajax():
        return jsonify({'success': False, 'error': mensaje}), status
    flash(mensaje, categoria)
    return redirect(url_destino)


def comprimir_imagen(file_storage, max_size=900):
    """Convierte cualquier foto (JPG, PNG, HEIC, WEBP) a JPEG liviano en data URL."""
    file_storage.stream.seek(0)
    img = Image.open(file_storage.stream)
    try:
        img.draft('RGB', (max_size * 2, max_size * 2))  # decodifica JPEG grandes mucho mas rapido
    except Exception:
        pass
    img = ImageOps.exif_transpose(img)
    if img.mode in ('RGBA', 'LA', 'P'):
        fondo = Image.new('RGB', img.size, (255, 255, 255))
        img_rgba = img.convert('RGBA')
        fondo.paste(img_rgba, mask=img_rgba.split()[-1])
        img = fondo
    elif img.mode != 'RGB':
        img = img.convert('RGB')
    img.thumbnail((max_size, max_size), Image.LANCZOS)
    buffer = BytesIO()
    img.save(buffer, format='JPEG', quality=80, optimize=True, progressive=True)
    b64 = base64.b64encode(buffer.getvalue()).decode('utf-8')
    return f"data:image/jpeg;base64,{b64}"
