"""Actividades del stand: Torneo de Ping Pong, Juego Inflable y Rifa.

- Inscripcion de personas con estado y metodo de pago.
- Torneo: llaves por eliminacion directa, sorteadas al azar. Si la cantidad
  de jugadores no es potencia de 2, algunos pasan directo (bye) en la 1a ronda,
  repartidos a lo largo de la llave para que nunca quede un jugador sin rival
  despues de la primera ronda.
- Rifa: premios configurables, sorteo aleatorio ponderado por cantidad de
  numeros comprados y un historial de sorteos que nunca se borra (se anula).
"""
import io
import logging
import math
import secrets
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import unicodedata

from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, send_file, abort
from sqlalchemy import update, case, func

from app import db
from models import ActividadConfig, ActividadRegistro, TorneoPartido, RifaPremio, RifaSorteo
from routes.stand import get_stand_or_404

actividades_bp = Blueprint('actividades', __name__, url_prefix='/s')

CHILE_TZ = ZoneInfo('America/Santiago')
TIPOS = ('torneo', 'inflable', 'rifa')
TABS = TIPOS + ('pagar',)
METODOS = ('efectivo', 'transferencia')
_rng = secrets.SystemRandom()


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _is_ajax():
    return request.headers.get('X-Requested-With') == 'XMLHttpRequest'


def _volver(codigo, tab, anchor=None):
    url = url_for('actividades.index', codigo=codigo, tab=tab)
    if anchor:
        url += f'#{anchor}'
    return redirect(url)


def bump(stand_id):
    """Sube la version de actividades del stand (dentro de la misma transaccion).
    Los celulares la consultan cada pocos segundos para actualizarse solos."""
    db.session.execute(
        update(ActividadConfig)
        .where(ActividadConfig.stand_id == stand_id)
        .values(version=func.coalesce(ActividadConfig.version, 0) + 1)
    )


def version_actual(stand_id):
    v = db.session.query(ActividadConfig.version).filter_by(stand_id=stand_id).scalar()
    return v or 0


def normalizar(texto):
    t = unicodedata.normalize('NFD', (texto or '').lower().strip())
    t = ''.join(c for c in t if unicodedata.category(c) != 'Mn')
    return ' '.join(t.split())


def get_config(stand):
    config = ActividadConfig.query.filter_by(stand_id=stand.id).first()
    if not config:
        config = ActividadConfig(stand_id=stand.id)
        db.session.add(config)
        db.session.commit()
    return config


def asegurar_premios(stand):
    """Crea los 2 premios por defecto la primera vez."""
    if RifaPremio.query.filter_by(stand_id=stand.id).count() == 0:
        db.session.add(RifaPremio(stand_id=stand.id, nombre='Premio 1', orden=1))
        db.session.add(RifaPremio(stand_id=stand.id, nombre='Premio 2', orden=2))
        db.session.commit()


def _parse_int(value, default=0, minimo=None):
    try:
        n = int(str(value).replace('.', '').replace('$', '').strip())
    except (TypeError, ValueError):
        return default
    if minimo is not None and n < minimo:
        return minimo
    return n


def _aplicar_pago(reg, pago):
    """pago: 'pendiente' | 'efectivo' | 'transferencia'."""
    if pago in METODOS:
        if reg.estado_pago != 'pagado' or reg.metodo_pago != pago:
            reg.pagado_at = datetime.now(timezone.utc)
        reg.estado_pago = 'pagado'
        reg.metodo_pago = pago
    else:
        reg.estado_pago = 'pendiente'
        reg.metodo_pago = None
        reg.pagado_at = None


def resumen_pagos(registros):
    pagados = [r for r in registros if r.pagado]
    return {
        'inscritos': len(registros),
        'entradas': sum(r.cantidad or 1 for r in registros),
        'pagados': len(pagados),
        'pendientes': len(registros) - len(pagados),
        'recaudado': sum(r.monto or 0 for r in pagados),
        'efectivo': sum(r.monto or 0 for r in pagados if r.metodo_pago == 'efectivo'),
        'transferencia': sum(r.monto or 0 for r in pagados if r.metodo_pago == 'transferencia'),
        'por_cobrar': sum(r.monto or 0 for r in registros if not r.pagado),
    }


def nombre_ronda(partidos_en_ronda):
    if partidos_en_ronda == 1:
        return 'Final'
    if partidos_en_ronda == 2:
        return 'Semifinal'
    if partidos_en_ronda == 4:
        return 'Cuartos de final'
    if partidos_en_ronda == 8:
        return 'Octavos de final'
    return f'{partidos_en_ronda}avos de final'


def _bit_reverse_order(n):
    """Orden 'bit reversal' de 0..n-1 (n potencia de 2). Reparte posiciones
    de forma pareja por toda la llave."""
    bits = int(math.log2(n)) if n > 1 else 0
    if bits == 0:
        return [0]
    return sorted(range(n), key=lambda i: int(format(i, f'0{bits}b')[::-1], 2))


def construir_llave(stand_id, jugador_ids):
    """Crea todos los partidos de la llave. Devuelve lista de TorneoPartido.

    Reglas:
    - Tamano de llave = siguiente potencia de 2 (40 jugadores -> 64).
    - byes = tamano - jugadores. Cada partido de 1a ronda tiene al menos 1
      jugador: los partidos 'bye' tienen 1 jugador que pasa directo.
    - Los byes se reparten con orden bit-reversal para equilibrar la llave.
    """
    jugadores = list(jugador_ids)
    _rng.shuffle(jugadores)
    n = len(jugadores)
    tamano = 1 << math.ceil(math.log2(n))
    total_rondas = int(math.log2(tamano))
    partidos_r1 = tamano // 2
    byes = tamano - n

    bye_set = set(_bit_reverse_order(partidos_r1)[:byes])

    partidos = []
    numero = 1
    idx = 0
    for pos in range(partidos_r1):
        if pos in bye_set:
            j1 = jugadores[idx]
            idx += 1
            p = TorneoPartido(stand_id=stand_id, ronda=1, posicion=pos, numero=numero,
                              jugador1_id=j1, jugador2_id=None, es_bye=True,
                              ganador_id=j1, estado='finalizado',
                              finalizado_at=datetime.now(timezone.utc),
                              puntos1=0, puntos2=0)
        else:
            j1, j2 = jugadores[idx], jugadores[idx + 1]
            idx += 2
            p = TorneoPartido(stand_id=stand_id, ronda=1, posicion=pos, numero=numero,
                              jugador1_id=j1, jugador2_id=j2, puntos1=0, puntos2=0)
        partidos.append(p)
        numero += 1

    for ronda in range(2, total_rondas + 1):
        for pos in range(tamano // (2 ** ronda)):
            partidos.append(TorneoPartido(stand_id=stand_id, ronda=ronda, posicion=pos,
                                          numero=numero, puntos1=0, puntos2=0))
            numero += 1

    # Propagar ganadores de los byes a la 2a ronda
    por_clave = {(p.ronda, p.posicion): p for p in partidos}
    for p in partidos:
        if p.ronda == 1 and p.es_bye:
            sig = por_clave.get((2, p.posicion // 2))
            if sig is not None:
                if p.posicion % 2 == 0:
                    sig.jugador1_id = p.ganador_id
                else:
                    sig.jugador2_id = p.ganador_id
    return partidos


def _siguiente_partido(partido):
    return TorneoPartido.query.filter_by(
        stand_id=partido.stand_id, ronda=partido.ronda + 1, posicion=partido.posicion // 2
    ).first()


def _datos_torneo(stand, participantes):
    partidos = TorneoPartido.query.filter_by(stand_id=stand.id).order_by(
        TorneoPartido.ronda, TorneoPartido.posicion).all()
    rondas = []
    if partidos:
        total_rondas = max(p.ronda for p in partidos)
        for r in range(1, total_rondas + 1):
            lista = [p for p in partidos if p.ronda == r]
            jugables = [p for p in lista if not p.es_bye]
            rondas.append({
                'numero': r,
                'nombre': nombre_ronda(len(lista)),
                'partidos': lista,
                'jugados': sum(1 for p in jugables if p.estado == 'finalizado'),
                'total': len(jugables),
                'byes': len(lista) - len(jugables),
            })

    # Mapa: de que partido viene cada slot (para mostrar "Ganador P#x")
    origen = {}
    por_clave = {(p.ronda, p.posicion): p for p in partidos}
    for p in partidos:
        if p.ronda > 1:
            a = por_clave.get((p.ronda - 1, p.posicion * 2))
            b = por_clave.get((p.ronda - 1, p.posicion * 2 + 1))
            origen[p.id] = (a.numero if a else None, b.numero if b else None)

    # Proximos partidos jugables en orden (ronda, numero): los 2 primeros van a las mesas
    cola = [p for p in partidos if not p.es_bye and p.estado == 'pendiente' and p.jugador1_id and p.jugador2_id]
    cola.sort(key=lambda p: (p.ronda, p.numero))
    esperando = [p for p in partidos if not p.es_bye and p.estado == 'pendiente' and not (p.jugador1_id and p.jugador2_id)]
    ronda_nombre = {r['numero']: r['nombre'] for r in rondas}

    final = rondas[-1]['partidos'][0] if rondas else None
    campeon = final.ganador if final and final.estado == 'finalizado' else None

    # Ranking / estadisticas por jugador
    en_llave = set()
    for p in partidos:
        if p.ronda == 1:
            if p.jugador1_id:
                en_llave.add(p.jugador1_id)
            if p.jugador2_id:
                en_llave.add(p.jugador2_id)

    stats = {}
    for reg in participantes:
        stats[reg.id] = {'reg': reg, 'pj': 0, 'pg': 0, 'pp': 0, 'pf': 0, 'pc': 0,
                         'byes': 0, 'estado': '', 'ronda_max': 0,
                         'en_llave': reg.id in en_llave}
    for p in partidos:
        for jid, mios, suyos in ((p.jugador1_id, p.puntos1 or 0, p.puntos2 or 0),
                                 (p.jugador2_id, p.puntos2 or 0, p.puntos1 or 0)):
            if not jid or jid not in stats:
                continue
            s = stats[jid]
            s['ronda_max'] = max(s['ronda_max'], p.ronda)
            if p.es_bye:
                s['byes'] += 1
                continue
            s['pf'] += mios
            s['pc'] += suyos
            if p.estado == 'finalizado':
                s['pj'] += 1
                if p.ganador_id == jid:
                    s['pg'] += 1
                else:
                    s['pp'] += 1
                    s['estado'] = f'Eliminado en {nombre_ronda(len([q for q in partidos if q.ronda == p.ronda]))}'
    for s in stats.values():
        if not s['en_llave']:
            s['estado'] = 'Fuera de la llave' if partidos else 'Inscrito'
        elif campeon and s['reg'].id == campeon.id:
            s['estado'] = 'Campeon'
        elif not s['estado']:
            s['estado'] = 'En competencia'
    ranking = sorted(stats.values(), key=lambda s: (
        s['estado'] != 'Campeon', -s['ronda_max'], -s['pg'], -(s['pf'] - s['pc']), -s['pf'],
        s['reg'].nombre.lower()))

    return {
        'partidos': partidos,
        'rondas': rondas,
        'origen': origen,
        'campeon': campeon,
        'ranking': ranking,
        'en_llave': en_llave,
        'fuera_llave': [r for r in participantes if partidos and r.id not in en_llave],
        'tamano': (len(rondas[0]['partidos']) * 2) if rondas else 0,
        'cola': cola,
        'esperando': len(esperando),
        'ronda_nombre': ronda_nombre,
    }


# ------------------------------------------------------------------
# Pagina principal
# ------------------------------------------------------------------

@actividades_bp.route('/<codigo>/actividades')
def index(codigo):
    stand = get_stand_or_404(codigo)
    config = get_config(stand)
    asegurar_premios(stand)
    tab = request.args.get('tab', 'torneo')
    if tab not in TABS:
        tab = 'torneo'

    registros = ActividadRegistro.query.filter_by(stand_id=stand.id).order_by(
        ActividadRegistro.created_at.asc()).all()
    por_tipo = {t: [r for r in registros if r.tipo == t] for t in TIPOS}
    resumen = {t: resumen_pagos(por_tipo[t]) for t in TIPOS}

    torneo = _datos_torneo(stand, por_tipo['torneo'])

    premios = RifaPremio.query.filter_by(stand_id=stand.id).order_by(RifaPremio.orden, RifaPremio.id).all()
    sorteos = RifaSorteo.query.filter_by(stand_id=stand.id).order_by(RifaSorteo.created_at.desc()).all()
    ganador_por_premio = {s.premio_id: s for s in sorteos if not s.anulado and s.premio_id}
    ganadores_ids = {s.registro_id for s in sorteos if not s.anulado and s.registro_id}
    rifa_pagados = [r for r in por_tipo['rifa'] if r.pagado]

    return render_template('actividades/index.html', stand=stand, config=config, tab=tab,
                           por_tipo=por_tipo, resumen=resumen, torneo=torneo,
                           premios=premios, sorteos=sorteos,
                           ganador_por_premio=ganador_por_premio,
                           ganadores_ids=ganadores_ids,
                           rifa_pagados=rifa_pagados,
                           total_recaudado=sum(resumen[t]['recaudado'] for t in TIPOS),
                           version=config.version or 0)


@actividades_bp.route('/<codigo>/actividades/estado')
def estado(codigo):
    stand = get_stand_or_404(codigo)
    resp = jsonify({'version': version_actual(stand.id)})
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@actividades_bp.route('/<codigo>/actividades/pago-datos', methods=['POST'])
def guardar_datos_pago(codigo):
    stand = get_stand_or_404(codigo)
    config = get_config(stand)
    campos = {'pago_titular': 120, 'pago_rut': 20, 'pago_banco': 60, 'pago_tipo_cuenta': 40,
              'pago_numero': 40, 'pago_email': 120}
    for campo, largo in campos.items():
        if campo in request.form:
            valor = ' '.join((request.form.get(campo) or '').split())[:largo]
            setattr(config, campo, valor or None)
    try:
        bump(stand.id)
        db.session.commit()
        flash('Datos de transferencia guardados. Ya se pueden escanear con el QR.', 'success')
    except Exception:
        db.session.rollback()
        logging.exception('Error guardando datos de pago')
        flash('No se pudieron guardar los datos. Intenta de nuevo.', 'danger')
    return _volver(codigo, 'pagar')


@actividades_bp.route('/<codigo>/actividades/pago-qr.svg')
def qr_pago(codigo):
    import qrcode
    import qrcode.image.svg
    from flask import make_response
    stand = get_stand_or_404(codigo)
    config = get_config(stand)
    if not config.datos_pago:
        abort(404)
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=2,
                       image_factory=qrcode.image.svg.SvgPathFillImage)
    qr.add_data(url_for('actividades.pagina_pago', codigo=stand.codigo_acceso, _external=True))
    qr.make(fit=True)
    buf = io.BytesIO()
    qr.make_image().save(buf)
    resp = make_response(buf.getvalue())
    resp.headers['Content-Type'] = 'image/svg+xml'
    resp.headers['Cache-Control'] = 'no-cache'
    return resp


@actividades_bp.route('/<codigo>/pagar')
def pagina_pago(codigo):
    """Pagina publica que abre el QR: datos de transferencia con boton copiar."""
    stand = get_stand_or_404(codigo)
    config = get_config(stand)
    return render_template('actividades/pagar.html', stand=stand, config=config)


@actividades_bp.route('/<codigo>/actividades/config', methods=['POST'])
def guardar_config(codigo):
    stand = get_stand_or_404(codigo)
    config = get_config(stand)
    tab = request.form.get('tab', 'torneo')
    try:
        config.cuota_torneo = _parse_int(request.form.get('cuota_torneo'), config.cuota_torneo, 0)
        config.cuota_inflable = _parse_int(request.form.get('cuota_inflable'), config.cuota_inflable, 0)
        config.cuota_rifa = _parse_int(request.form.get('cuota_rifa'), config.cuota_rifa, 0)
        nombre = (request.form.get('torneo_nombre') or '').strip()
        if nombre:
            config.torneo_nombre = nombre[:100]
        bump(stand.id)
        db.session.commit()
        flash('Configuración guardada. Las nuevas cuotas aplican a los próximos registros.', 'success')
    except Exception:
        db.session.rollback()
        logging.exception('Error guardando config de actividades')
        flash('No se pudo guardar la configuración.', 'danger')
    return _volver(codigo, tab)


# ------------------------------------------------------------------
# Registros (comunes a las 3 actividades)
# ------------------------------------------------------------------

@actividades_bp.route('/<codigo>/actividades/<tipo>/registrar', methods=['POST'])
def registrar(codigo, tipo):
    stand = get_stand_or_404(codigo)
    if tipo not in TIPOS:
        abort(404)
    config = get_config(stand)
    nombre = (request.form.get('nombre') or '').strip()
    if not nombre:
        flash('El nombre es obligatorio.', 'danger')
        return _volver(codigo, tipo)
    cantidad = 1 if tipo == 'torneo' else _parse_int(request.form.get('cantidad'), 1, 1)
    cantidad = min(cantidad, 500)
    client_token = (request.form.get('_token') or '').strip()[:64] or None
    # En fila por stand: un reintento que llega mientras el primero se guarda no duplica
    db.session.query(ActividadConfig).filter_by(stand_id=stand.id).with_for_update().first()
    if client_token:
        ya = ActividadRegistro.query.filter_by(stand_id=stand.id, client_token=client_token).first()
        if ya:
            flash(f'Registro guardado: {ya.nombre}', 'success')
            return _volver(codigo, tipo, f'reg-{ya.id}')

    homonimos = [r for r in ActividadRegistro.query.filter_by(stand_id=stand.id, tipo=tipo).all()
                 if normalizar(r.nombre) == normalizar(nombre)]

    reg = ActividadRegistro(
        stand_id=stand.id, tipo=tipo, nombre=nombre[:100],
        descripcion=(request.form.get('descripcion') or '').strip()[:200] or None,
        cantidad=cantidad, monto=cantidad * config.cuota(tipo), client_token=client_token,
    )
    _aplicar_pago(reg, request.form.get('pago', 'pendiente'))
    try:
        db.session.add(reg)
        bump(stand.id)
        db.session.commit()
    except Exception:
        db.session.rollback()
        logging.exception('Error registrando en actividad')
        flash('No se pudo guardar. Revisa tu conexión e intenta de nuevo (no se duplicará).', 'danger')
        return _volver(codigo, tipo)

    if homonimos:
        flash(f'Ojo: ya había otra persona llamada "{homonimos[0].nombre}". Se guardó igual; '
              f'si fue un error, elimina el repetido.', 'warning')
    elif tipo == 'torneo' and TorneoPartido.query.filter_by(stand_id=stand.id).count():
        flash(f'Registro guardado: {reg.nombre} (ojo: las llaves ya están hechas; queda fuera hasta que las vuelvas a sortear).', 'warning')
    else:
        flash(f'Registro guardado: {reg.nombre}', 'success')
    return _volver(codigo, tipo, f'reg-{reg.id}')


@actividades_bp.route('/<codigo>/actividades/registro/<int:reg_id>/editar', methods=['POST'])
def editar_registro(codigo, reg_id):
    stand = get_stand_or_404(codigo)
    reg = ActividadRegistro.query.filter_by(id=reg_id, stand_id=stand.id).first_or_404()
    config = get_config(stand)
    nombre = (request.form.get('nombre') or '').strip()
    if nombre:
        reg.nombre = nombre[:100]
    reg.descripcion = (request.form.get('descripcion') or '').strip()[:200] or None
    if reg.tipo != 'torneo':
        nueva_cant = min(_parse_int(request.form.get('cantidad'), reg.cantidad or 1, 1), 500)
        if nueva_cant != reg.cantidad:
            reg.cantidad = nueva_cant
            reg.monto = nueva_cant * config.cuota(reg.tipo)
    if 'monto' in request.form and request.form.get('monto', '').strip() != '':
        reg.monto = _parse_int(request.form.get('monto'), reg.monto, 0)
    if 'pago' in request.form:
        _aplicar_pago(reg, request.form.get('pago'))
    try:
        bump(stand.id)
        db.session.commit()
        flash('Registro actualizado.', 'success')
    except Exception:
        db.session.rollback()
        flash('No se pudo actualizar.', 'danger')
    return _volver(codigo, reg.tipo, f'reg-{reg.id}')


@actividades_bp.route('/<codigo>/actividades/registro/<int:reg_id>/pago', methods=['POST'])
def cambiar_pago(codigo, reg_id):
    stand = get_stand_or_404(codigo)
    reg = ActividadRegistro.query.filter_by(id=reg_id, stand_id=stand.id).first_or_404()
    _aplicar_pago(reg, request.form.get('pago', 'pendiente'))
    try:
        bump(stand.id)
        db.session.commit()
    except Exception:
        db.session.rollback()
        if _is_ajax():
            return jsonify({'success': False, 'error': 'No se pudo guardar el pago. Revisa tu conexión e intenta de nuevo.'}), 500
        flash('No se pudo guardar el pago.', 'danger')
        return _volver(codigo, reg.tipo, f'reg-{reg.id}')
    if _is_ajax():
        return jsonify({'success': True, 'estado_pago': reg.estado_pago, 'metodo_pago': reg.metodo_pago,
                        'version': version_actual(stand.id)})
    return _volver(codigo, reg.tipo, f'reg-{reg.id}')


@actividades_bp.route('/<codigo>/actividades/registro/<int:reg_id>/eliminar', methods=['POST'])
def eliminar_registro(codigo, reg_id):
    stand = get_stand_or_404(codigo)
    reg = ActividadRegistro.query.filter_by(id=reg_id, stand_id=stand.id).first_or_404()
    tipo = reg.tipo
    if tipo == 'torneo':
        en_llave = TorneoPartido.query.filter(
            TorneoPartido.stand_id == stand.id,
            (TorneoPartido.jugador1_id == reg.id) | (TorneoPartido.jugador2_id == reg.id)
        ).count()
        if en_llave:
            flash(f'{reg.nombre} ya está en las llaves. Reinicia las llaves antes de eliminar.', 'warning')
            return _volver(codigo, tipo, f'reg-{reg.id}')
    if tipo == 'rifa':
        gano = RifaSorteo.query.filter_by(stand_id=stand.id, registro_id=reg.id, anulado=False).count()
        if gano:
            flash(f'{reg.nombre} ganó un sorteo. Anula ese sorteo antes de eliminar.', 'warning')
            return _volver(codigo, tipo, f'reg-{reg.id}')
    try:
        nombre = reg.nombre
        db.session.delete(reg)
        bump(stand.id)
        db.session.commit()
        flash(f'Registro eliminado: {nombre}.', 'success')
    except Exception:
        db.session.rollback()
        logging.exception('Error eliminando registro')
        flash('No se pudo eliminar.', 'danger')
    return _volver(codigo, tipo)


# ------------------------------------------------------------------
# Torneo
# ------------------------------------------------------------------

@actividades_bp.route('/<codigo>/actividades/torneo/generar', methods=['POST'])
def generar_llaves(codigo):
    stand = get_stand_or_404(codigo)
    solo_pagados = request.form.get('solo_pagados') == '1'
    query = ActividadRegistro.query.filter_by(stand_id=stand.id, tipo='torneo')
    if solo_pagados:
        query = query.filter_by(estado_pago='pagado')
    ids = [r.id for r in query.all()]
    if len(ids) < 2:
        flash('Se necesitan al menos 2 participantes' + (' pagados' if solo_pagados else '') + ' para armar las llaves.', 'warning')
        return _volver(codigo, 'torneo', 'llaves')
    try:
        TorneoPartido.query.filter_by(stand_id=stand.id).delete(synchronize_session=False)
        for p in construir_llave(stand.id, ids):
            db.session.add(p)
        bump(stand.id)
        db.session.commit()
        tamano = 1 << math.ceil(math.log2(len(ids)))
        byes = tamano - len(ids)
        msg = f'Llaves sorteadas: {len(ids)} jugadores, parte en {nombre_ronda(tamano // 2)}.'
        if byes:
            msg += f' {byes} pasan directo a la 2a ronda.'
        flash(msg, 'success')
    except Exception:
        db.session.rollback()
        logging.exception('Error generando llaves')
        flash('No se pudieron generar las llaves.', 'danger')
    return _volver(codigo, 'torneo', 'llaves')


@actividades_bp.route('/<codigo>/actividades/torneo/reiniciar', methods=['POST'])
def reiniciar_llaves(codigo):
    stand = get_stand_or_404(codigo)
    try:
        TorneoPartido.query.filter_by(stand_id=stand.id).delete(synchronize_session=False)
        bump(stand.id)
        db.session.commit()
        flash('Llaves eliminadas. Los inscritos se mantienen.', 'success')
    except Exception:
        db.session.rollback()
        flash('No se pudieron reiniciar las llaves.', 'danger')
    return _volver(codigo, 'torneo', 'llaves')


def _get_partido(stand, partido_id):
    return TorneoPartido.query.filter_by(id=partido_id, stand_id=stand.id).first_or_404()


@actividades_bp.route('/<codigo>/actividades/torneo/partido/<int:partido_id>/punto', methods=['POST'])
def sumar_punto(codigo, partido_id):
    stand = get_stand_or_404(codigo)
    p = _get_partido(stand, partido_id)
    if p.es_bye or not p.jugador1_id or not p.jugador2_id:
        return jsonify({'success': False, 'error': 'El partido aún no tiene ambos jugadores.'}), 400
    jugador = request.form.get('jugador')
    if jugador not in ('1', '2'):
        return jsonify({'success': False, 'error': 'Jugador inválido.'}), 400
    delta = 1 if request.form.get('delta', '1') != '-1' else -1
    col = TorneoPartido.puntos1 if jugador == '1' else TorneoPartido.puntos2
    nuevo = func.coalesce(col, 0) + delta
    # Suma atomica en la base de datos: si dos celulares tocan a la vez, no se pierde ningun punto
    res = db.session.execute(
        update(TorneoPartido)
        .where(TorneoPartido.id == p.id, TorneoPartido.estado == 'pendiente')
        .values({col: case((nuevo < 0, 0), else_=nuevo)})
    )
    if res.rowcount == 0:
        db.session.rollback()
        return jsonify({'success': False, 'error': 'El partido ya terminó. Deshaz el resultado para editar.'}), 400
    bump(stand.id)
    db.session.commit()
    db.session.refresh(p)
    return jsonify({'success': True, 'puntos1': p.puntos1, 'puntos2': p.puntos2, 'version': version_actual(stand.id)})


@actividades_bp.route('/<codigo>/actividades/torneo/partido/<int:partido_id>/marcador', methods=['POST'])
def fijar_marcador(codigo, partido_id):
    stand = get_stand_or_404(codigo)
    p = _get_partido(stand, partido_id)
    if p.es_bye or p.estado == 'finalizado':
        flash('Ese partido no se puede editar.', 'warning')
        return _volver(codigo, 'torneo', f'partido-{p.id}')
    p.puntos1 = _parse_int(request.form.get('puntos1'), p.puntos1 or 0, 0)
    p.puntos2 = _parse_int(request.form.get('puntos2'), p.puntos2 or 0, 0)
    bump(stand.id)
    db.session.commit()
    return _volver(codigo, 'torneo', f'partido-{p.id}')


def _finalizar_partido(codigo, stand, p, ganador_slot, walkover=False):
    """Marca el ganador (slot '1' o '2') y lo pasa a la siguiente ronda.
    Solo si el partido sigue pendiente: si otro celular ya lo marco, no se pisa."""
    if p.es_bye or not p.jugador1_id or not p.jugador2_id:
        flash('El partido aún no tiene ambos jugadores.', 'warning')
        return _volver(codigo, 'torneo', f'partido-{p.id}')
    if ganador_slot not in ('1', '2'):
        abort(400)
    ganador_id = p.jugador1_id if ganador_slot == '1' else p.jugador2_id
    try:
        res = db.session.execute(
            update(TorneoPartido)
            .where(TorneoPartido.id == p.id, TorneoPartido.estado == 'pendiente')
            .values(ganador_id=ganador_id, estado='finalizado', walkover=walkover,
                    finalizado_at=datetime.now(timezone.utc))
        )
        if res.rowcount == 0:
            db.session.rollback()
            flash('Ese partido ya tenía ganador (lo marcaron desde otro celular).', 'warning')
            return _volver(codigo, 'torneo', f'partido-{p.id}')
        sig = _siguiente_partido(p)
        if sig:
            if p.posicion % 2 == 0:
                sig.jugador1_id = ganador_id
            else:
                sig.jugador2_id = ganador_id
        bump(stand.id)
        db.session.commit()
        ganador = p.jugador1 if ganador_slot == '1' else p.jugador2
        perdedor = p.jugador2 if ganador_slot == '1' else p.jugador1
        if sig is None:
            flash(f'🏆 ¡{ganador.nombre} gana el torneo!', 'success')
        elif walkover:
            flash(f'{perdedor.nombre} no se presentó: {ganador.nombre} avanza al partido #{sig.numero} (W.O.).', 'success')
        else:
            flash(f'{ganador.nombre} gana el partido #{p.numero} y avanza al #{sig.numero}.', 'success')
    except Exception:
        db.session.rollback()
        logging.exception('Error marcando ganador')
        flash('No se pudo registrar el resultado. Revisa tu conexión e intenta de nuevo.', 'danger')
    return _volver(codigo, 'torneo', f'partido-{p.id}')


@actividades_bp.route('/<codigo>/actividades/torneo/partido/<int:partido_id>/ganador', methods=['POST'])
def marcar_ganador(codigo, partido_id):
    stand = get_stand_or_404(codigo)
    p = _get_partido(stand, partido_id)
    return _finalizar_partido(codigo, stand, p, request.form.get('jugador'))


@actividades_bp.route('/<codigo>/actividades/torneo/partido/<int:partido_id>/wo', methods=['POST'])
def no_se_presento(codigo, partido_id):
    """'jugador' = el que NO se presento; gana el otro por W.O."""
    stand = get_stand_or_404(codigo)
    p = _get_partido(stand, partido_id)
    ausente = request.form.get('jugador')
    if ausente not in ('1', '2'):
        abort(400)
    return _finalizar_partido(codigo, stand, p, '2' if ausente == '1' else '1', walkover=True)


@actividades_bp.route('/<codigo>/actividades/torneo/partido/<int:partido_id>/deshacer', methods=['POST'])
def deshacer_ganador(codigo, partido_id):
    stand = get_stand_or_404(codigo)
    p = _get_partido(stand, partido_id)
    if p.es_bye or p.estado != 'finalizado':
        flash('No hay resultado que deshacer.', 'warning')
        return _volver(codigo, 'torneo', f'partido-{p.id}')
    sig = _siguiente_partido(p)
    if sig and sig.estado == 'finalizado':
        flash(f'Primero deshaz el partido #{sig.numero}, que ya se jugó.', 'warning')
        return _volver(codigo, 'torneo', f'partido-{p.id}')
    try:
        if sig:
            if p.posicion % 2 == 0:
                sig.jugador1_id = None
            else:
                sig.jugador2_id = None
            sig.puntos1 = 0
            sig.puntos2 = 0
        p.ganador_id = None
        p.estado = 'pendiente'
        p.finalizado_at = None
        p.walkover = False
        bump(stand.id)
        db.session.commit()
        flash(f'Resultado del partido #{p.numero} deshecho.', 'success')
    except Exception:
        db.session.rollback()
        flash('No se pudo deshacer.', 'danger')
    return _volver(codigo, 'torneo', f'partido-{p.id}')


# ------------------------------------------------------------------
# Rifa
# ------------------------------------------------------------------

@actividades_bp.route('/<codigo>/actividades/rifa/premios', methods=['POST'])
def agregar_premio(codigo):
    stand = get_stand_or_404(codigo)
    nombre = (request.form.get('nombre') or '').strip()
    if not nombre:
        flash('Escribe el nombre del premio.', 'danger')
        return _volver(codigo, 'rifa', 'premios')
    orden = (db.session.query(db.func.max(RifaPremio.orden)).filter_by(stand_id=stand.id).scalar() or 0) + 1
    db.session.add(RifaPremio(stand_id=stand.id, nombre=nombre[:150], orden=orden))
    bump(stand.id)
    db.session.commit()
    flash('Premio agregado.', 'success')
    return _volver(codigo, 'rifa', 'premios')


@actividades_bp.route('/<codigo>/actividades/rifa/premio/<int:premio_id>/editar', methods=['POST'])
def editar_premio(codigo, premio_id):
    stand = get_stand_or_404(codigo)
    premio = RifaPremio.query.filter_by(id=premio_id, stand_id=stand.id).first_or_404()
    nombre = (request.form.get('nombre') or '').strip()
    if nombre:
        premio.nombre = nombre[:150]
        bump(stand.id)
        db.session.commit()
        flash('Premio actualizado.', 'success')
    return _volver(codigo, 'rifa', 'premios')


@actividades_bp.route('/<codigo>/actividades/rifa/premio/<int:premio_id>/eliminar', methods=['POST'])
def eliminar_premio(codigo, premio_id):
    stand = get_stand_or_404(codigo)
    premio = RifaPremio.query.filter_by(id=premio_id, stand_id=stand.id).first_or_404()
    if RifaSorteo.query.filter_by(premio_id=premio.id, anulado=False).count():
        flash('Ese premio ya fue sorteado. Anula el sorteo antes de eliminarlo.', 'warning')
        return _volver(codigo, 'rifa', 'premios')
    RifaSorteo.query.filter_by(premio_id=premio.id).update({'premio_id': None}, synchronize_session=False)
    db.session.delete(premio)
    bump(stand.id)
    db.session.commit()
    flash('Premio eliminado.', 'success')
    return _volver(codigo, 'rifa', 'premios')


@actividades_bp.route('/<codigo>/actividades/rifa/sortear', methods=['POST'])
def sortear(codigo):
    stand = get_stand_or_404(codigo)
    # Bloquea el premio mientras se sortea: si dos celulares tocan "Sortear" a la vez,
    # solo uno gana; el otro recibe el aviso de que ya tiene ganador.
    premio = RifaPremio.query.filter_by(id=_parse_int(request.form.get('premio_id'), 0),
                                        stand_id=stand.id).with_for_update().first()

    def error(msg, status=400):
        if _is_ajax():
            return jsonify({'success': False, 'error': msg}), status
        flash(msg, 'warning')
        return _volver(codigo, 'rifa', 'sorteo')

    if not premio:
        return error('Elige un premio para sortear.')
    if RifaSorteo.query.filter_by(premio_id=premio.id, anulado=False).count():
        return error(f'"{premio.nombre}" ya tiene ganador. Anula ese sorteo si quieres repetirlo.')

    excluir = request.form.get('excluir_ganadores', '1') == '1'
    participantes = ActividadRegistro.query.filter_by(stand_id=stand.id, tipo='rifa', estado_pago='pagado').all()
    if excluir:
        ya_ganaron = {s.registro_id for s in RifaSorteo.query.filter_by(stand_id=stand.id, anulado=False).all()}
        participantes = [p for p in participantes if p.id not in ya_ganaron]
    if not participantes:
        return error('No hay participantes pagados disponibles para el sorteo.')

    # Cada numero comprado es una chance
    bolsa = []
    for p in participantes:
        bolsa.extend([p] * max(1, p.cantidad or 1))
    ganador = _rng.choice(bolsa)

    sorteo = RifaSorteo(
        stand_id=stand.id, premio_id=premio.id, premio_nombre=premio.nombre,
        registro_id=ganador.id, ganador_nombre=ganador.nombre,
        ganador_descripcion=ganador.descripcion,
        participantes_en_sorteo=len(participantes), numeros_en_sorteo=len(bolsa),
    )
    db.session.add(sorteo)
    bump(stand.id)
    db.session.commit()

    if _is_ajax():
        nombres = [p.nombre for p in participantes]
        return jsonify({
            'success': True,
            'ganador': ganador.nombre,
            'descripcion': ganador.descripcion or '',
            'premio': premio.nombre,
            'participantes': len(participantes),
            'numeros': len(bolsa),
            'nombres': nombres[:80],
        })
    flash(f'Ganador de "{premio.nombre}": {ganador.nombre}', 'success')
    return _volver(codigo, 'rifa', 'historial')


@actividades_bp.route('/<codigo>/actividades/rifa/sorteo/<int:sorteo_id>/anular', methods=['POST'])
def anular_sorteo(codigo, sorteo_id):
    stand = get_stand_or_404(codigo)
    sorteo = RifaSorteo.query.filter_by(id=sorteo_id, stand_id=stand.id).first_or_404()
    if not sorteo.anulado:
        sorteo.anulado = True
        sorteo.motivo_anulacion = (request.form.get('motivo') or '').strip()[:200] or None
        bump(stand.id)
        db.session.commit()
        flash(f'Sorteo de "{sorteo.premio_nombre}" anulado. Queda en el historial y puedes volver a sortear.', 'success')
    return _volver(codigo, 'rifa', 'historial')


# ------------------------------------------------------------------
# Excel
# ------------------------------------------------------------------

def _fmt_dt(dt):
    if not dt:
        return ''
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(CHILE_TZ).strftime('%d/%m/%Y %H:%M')


@actividades_bp.route('/<codigo>/actividades/excel')
def exportar_excel(codigo):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment

    stand = get_stand_or_404(codigo)
    registros = ActividadRegistro.query.filter_by(stand_id=stand.id).order_by(ActividadRegistro.created_at).all()
    header_font = Font(bold=True, color='FFFFFF')
    header_fill = PatternFill('solid', fgColor='1A1A2E')

    wb = Workbook()
    wb.remove(wb.active)

    def hoja(titulo, columnas, filas, anchos):
        ws = wb.create_sheet(titulo)
        ws.append(columnas)
        for c in ws[1]:
            c.font = header_font
            c.fill = header_fill
            c.alignment = Alignment(horizontal='center')
        for f in filas:
            ws.append(f)
        for i, w in enumerate(anchos, start=1):
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
        ws.freeze_panes = 'A2'
        return ws

    etiquetas = {'torneo': 'Torneo', 'inflable': 'Inflable', 'rifa': 'Rifa'}
    for tipo in TIPOS:
        lista = [r for r in registros if r.tipo == tipo]
        filas = [[i, r.nombre, r.descripcion or '', r.cantidad or 1, r.monto or 0,
                  'Pagado' if r.pagado else 'Pendiente', (r.metodo_pago or '').capitalize(),
                  _fmt_dt(r.created_at), _fmt_dt(r.pagado_at)] for i, r in enumerate(lista, 1)]
        res = resumen_pagos(lista)
        filas.append([])
        filas.append(['', 'TOTAL RECAUDADO', '', res['entradas'], res['recaudado']])
        filas.append(['', 'Efectivo', '', '', res['efectivo']])
        filas.append(['', 'Transferencia', '', '', res['transferencia']])
        filas.append(['', 'Por cobrar', '', '', res['por_cobrar']])
        hoja(etiquetas[tipo], ['#', 'Nombre', 'Descripcion', 'Cantidad', 'Monto', 'Estado', 'Metodo',
                               'Registrado', 'Pagado'], filas, [5, 26, 30, 10, 10, 11, 14, 17, 17])

    torneo = _datos_torneo(stand, [r for r in registros if r.tipo == 'torneo'])
    filas = []
    for ronda in torneo['rondas']:
        for p in ronda['partidos']:
            filas.append([ronda['nombre'], p.numero,
                          p.jugador1.nombre if p.jugador1 else '',
                          '' if p.es_bye else (p.puntos1 or 0),
                          '' if p.es_bye else (p.puntos2 or 0),
                          'Pasa directo' if p.es_bye else (p.jugador2.nombre if p.jugador2 else ''),
                          p.ganador.nombre if p.ganador else '',
                          'W.O. (no se presentó)' if p.walkover else ''])
    hoja('Llaves', ['Ronda', 'Partido', 'Jugador 1', 'Pts 1', 'Pts 2', 'Jugador 2', 'Ganador', 'Nota'],
         filas, [20, 9, 24, 7, 7, 24, 24, 22])

    filas = [[i, s['reg'].nombre, s['estado'], s['pj'], s['pg'], s['pp'], s['pf'], s['pc'], s['pf'] - s['pc']]
             for i, s in enumerate(torneo['ranking'], 1)]
    hoja('Ranking', ['#', 'Jugador', 'Estado', 'PJ', 'PG', 'PP', 'Pts a favor', 'Pts en contra', 'Dif'],
         filas, [5, 24, 26, 6, 6, 6, 12, 13, 7])

    sorteos = RifaSorteo.query.filter_by(stand_id=stand.id).order_by(RifaSorteo.created_at).all()
    filas = [[_fmt_dt(s.created_at), s.premio_nombre, s.ganador_nombre, s.ganador_descripcion or '',
              s.participantes_en_sorteo, s.numeros_en_sorteo, 'ANULADO' if s.anulado else 'Valido',
              s.motivo_anulacion or ''] for s in sorteos]
    hoja('Sorteos Rifa', ['Fecha', 'Premio', 'Ganador', 'Descripcion', 'Participantes', 'Numeros',
                          'Estado', 'Motivo anulacion'], filas, [17, 22, 24, 28, 13, 10, 10, 24])

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    fecha = datetime.now(CHILE_TZ).strftime('%Y-%m-%d')
    return send_file(output, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                     as_attachment=True, download_name=f'actividades_{stand.codigo_acceso}_{fecha}.xlsx')
