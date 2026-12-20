import string
import random
import base64
from io import BytesIO
from flask import Blueprint, render_template, request, redirect, url_for, flash
from PIL import Image, ImageOps
from app import db
from models import Stand

main_bp = Blueprint('main', __name__)


def generar_codigo(length=6):
    chars = string.ascii_uppercase + string.digits
    while True:
        codigo = ''.join(random.choices(chars, k=length))
        if not Stand.query.filter_by(codigo_acceso=codigo).first():
            return codigo


from routes.utils import comprimir_imagen  # noqa: E402,F401  (se reexporta)


@main_bp.route('/')
def index():
    stands = Stand.query.filter_by(activo=True).order_by(Stand.created_at.desc()).all()
    return render_template('index.html', stands=stands)


@main_bp.route('/crear-stand', methods=['POST'])
def crear_stand():
    import logging
    nombre = request.form.get('nombre', '').strip()[:100]
    if not nombre:
        flash('El nombre del stand es obligatorio.', 'danger')
        return redirect(url_for('main.index'))

    # Doble toque / reintento: el formulario trae un token unico; si ya se uso, no duplicar
    client_token = (request.form.get('_token') or '').strip()[:64] or None
    if client_token:
        ya = Stand.query.filter_by(client_token=client_token).first()
        if ya:
            return redirect(url_for('main.stand_creado', codigo=ya.codigo_acceso))

    foto = None
    if 'foto' in request.files and request.files['foto'].filename:
        try:
            foto = comprimir_imagen(request.files['foto'])
        except Exception:
            logging.exception('Error procesando foto de stand')
            flash('No se pudo leer la foto. Prueba con otra o súbela como JPG/PNG.', 'danger')
            return redirect(url_for('main.index'))

    try:
        codigo = generar_codigo()
        stand = Stand(nombre=nombre, foto=foto, codigo_acceso=codigo, client_token=client_token)
        db.session.add(stand)
        db.session.commit()
    except Exception:
        db.session.rollback()
        logging.exception('Error creando stand')
        flash('No se pudo crear el stand. Revisa tu conexión e intenta de nuevo.', 'danger')
        return redirect(url_for('main.index'))

    return redirect(url_for('main.stand_creado', codigo=codigo))


@main_bp.route('/stand-creado/<codigo>')
def stand_creado(codigo):
    stand = Stand.query.filter_by(codigo_acceso=codigo).first_or_404()
    return render_template('stand_creado.html', stand=stand)


# ---------------------------------------------------------------------------
# Fotos servidas como archivos con cache del navegador (antes iban incrustadas
# en cada pagina, lo que hacia lentas las pantallas con muchos productos).
# ---------------------------------------------------------------------------
import hashlib as _hashlib
from flask import abort as _abort, make_response as _make_response


def foto_version(foto):
    if not foto:
        return None
    return _hashlib.md5(foto.encode('utf-8', 'ignore')).hexdigest()[:10]


def foto_url(obj, tipo):
    """URL cacheable de la foto de un Producto o Stand (o None)."""
    foto = getattr(obj, 'foto', None)
    if not foto:
        return None
    if not str(foto).startswith('data:'):
        return foto  # URL externa
    return url_for('main.media_foto', tipo=tipo, obj_id=obj.id, v=foto_version(foto))


@main_bp.route('/media/<tipo>/<int:obj_id>.jpg')
def media_foto(tipo, obj_id):
    from models import Producto
    modelo = {'producto': Producto, 'stand': Stand}.get(tipo)
    if not modelo:
        _abort(404)
    obj = db.session.get(modelo, obj_id)
    if not obj or not obj.foto or not str(obj.foto).startswith('data:'):
        _abort(404)
    try:
        cabecera, datos = obj.foto.split(',', 1)
        mime = cabecera[5:].split(';')[0] or 'image/jpeg'
        contenido = base64.b64decode(datos)
    except Exception:
        _abort(404)
    resp = _make_response(contenido)
    resp.headers['Content-Type'] = mime
    if request.args.get('v'):
        resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    else:
        resp.headers['Cache-Control'] = 'public, max-age=300'
    return resp
