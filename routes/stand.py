import logging
from flask import Blueprint, render_template, request, redirect, url_for, flash, abort, jsonify
from sqlalchemy import func
from app import db
from models import Stand, Producto, Promocion, Venta, DetalleVenta, Integrante, SesionVenta, SesionIntegrante
from routes.utils import comprimir_imagen, parse_monto, error_respuesta, es_ajax

stand_bp = Blueprint('stand', __name__, url_prefix='/s')


def get_stand_or_404(codigo):
    stand = Stand.query.filter_by(codigo_acceso=codigo, activo=True).first()
    if not stand:
        abort(404)
    return stand


@stand_bp.route('/<codigo>')
def dashboard(codigo):
    stand = get_stand_or_404(codigo)

    productos_activos = stand.productos.filter_by(activo=True).count()

    # Filter stats by active session
    try:
        sesion_abierta = SesionVenta.query.filter_by(
            stand_id=stand.id, estado='abierta'
        ).order_by(SesionVenta.fecha.desc()).first()
    except Exception:
        sesion_abierta = None

    if sesion_abierta:
        total_ventas = Venta.query.filter_by(stand_id=stand.id, sesion_id=sesion_abierta.id).count()
        ventas_pendientes = Venta.query.filter_by(stand_id=stand.id, sesion_id=sesion_abierta.id, estado_entrega='pendiente').count()
        total_recaudado = db.session.query(func.coalesce(func.sum(Venta.total_final), 0)).filter_by(stand_id=stand.id, sesion_id=sesion_abierta.id).scalar()
        inversion_sesion = sesion_abierta.inversion or 0
    else:
        total_ventas = 0
        ventas_pendientes = 0
        total_recaudado = 0
        inversion_sesion = 0

    ganancia_neta = total_recaudado - inversion_sesion

    productos_con_stock = stand.productos.filter(
        Producto.stock.isnot(None), Producto.activo == True
    ).order_by(Producto.nombre).all()

    return render_template('stand/dashboard.html', stand=stand,
                           total_ventas=total_ventas,
                           productos_activos=productos_activos,
                           ventas_pendientes=ventas_pendientes,
                           total_recaudado=total_recaudado,
                           ganancia_neta=ganancia_neta,
                           inversion_sesion=inversion_sesion,
                           sesion_abierta=sesion_abierta,
                           productos_con_stock=productos_con_stock)


@stand_bp.route('/<codigo>/editar', methods=['POST'])
def editar_stand(codigo):
    stand = get_stand_or_404(codigo)
    try:
        nombre = request.form.get('nombre', '').strip()
        if nombre:
            stand.nombre = nombre
        if 'foto' in request.files and request.files['foto'].filename:
            try:
                stand.foto = comprimir_imagen(request.files['foto'])
            except Exception:
                flash('Error al procesar la imagen.', 'danger')
                return redirect(url_for('stand.dashboard', codigo=codigo))
        if request.form.get('quitar_foto') == '1':
            stand.foto = None
        db.session.commit()
        flash('Stand actualizado.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al actualizar stand: {e}', 'danger')
    return redirect(url_for('stand.dashboard', codigo=codigo))


@stand_bp.route('/<codigo>/eliminar', methods=['POST'])
def eliminar_stand(codigo):
    stand = get_stand_or_404(codigo)
    try:
        stand.activo = False
        db.session.commit()
        flash(f'Stand "{stand.nombre}" eliminado.', 'info')
        return redirect(url_for('main.index'))
    except Exception as e:
        db.session.rollback()
        flash(f'Error al eliminar stand: {e}', 'danger')
        return redirect(url_for('stand.dashboard', codigo=codigo))


@stand_bp.route('/<codigo>/productos', methods=['GET', 'POST'])
def productos(codigo):
    stand = get_stand_or_404(codigo)

    if request.method == 'POST':
        volver = url_for('stand.productos', codigo=codigo)
        nombre = request.form.get('nombre', '').strip()[:100]
        precio = parse_monto(request.form.get('precio', ''))

        if not nombre:
            return error_respuesta('Escribe el nombre del producto.', volver)
        if precio is None or precio < 0:
            return error_respuesta('Escribe el precio solo con números (ej: 2500 o 2.500).', volver)

        # Reintento o doble toque: si ya se guardo con este token, devolver el mismo
        db.session.query(Stand).filter_by(id=stand.id).with_for_update().first()
        client_token = (request.form.get('_token') or '').strip()[:64] or None
        if client_token:
            ya = Producto.query.filter_by(stand_id=stand.id, client_token=client_token).first()
            if ya:
                if es_ajax():
                    return jsonify({'success': True, 'id': ya.id, 'nombre': ya.nombre, 'duplicado': True})
                flash(f'Producto "{ya.nombre}" agregado.', 'success')
                return redirect(volver)

        # Evitar dos productos con el mismo nombre en el stand
        existente = Producto.query.filter(Producto.stand_id == stand.id,
                                          func.lower(Producto.nombre) == nombre.lower()).first()
        if existente:
            return error_respuesta(f'Ya existe un producto llamado "{existente.nombre}". Edítalo o usa otro nombre.',
                                   volver, categoria='warning')

        stock_txt = request.form.get('stock', '').strip()
        stock_val = None
        if stock_txt:
            stock_val = parse_monto(stock_txt)
            if stock_val is None or stock_val < 0:
                return error_respuesta('El stock debe ser un número (o déjalo vacío si no tiene límite).', volver)

        foto = None
        if 'foto' in request.files and request.files['foto'].filename:
            try:
                foto = comprimir_imagen(request.files['foto'])
            except Exception:
                logging.exception('Error procesando foto de producto')
                return error_respuesta('No se pudo leer la foto. Prueba con otra o súbela como JPG/PNG.', volver)

        try:
            producto = Producto(stand_id=stand.id, nombre=nombre, precio=precio, stock=stock_val,
                                foto=foto, client_token=client_token)
            db.session.add(producto)
            db.session.commit()
        except Exception:
            db.session.rollback()
            logging.exception('Error guardando producto')
            return error_respuesta('No se pudo guardar el producto. Revisa tu conexión e intenta de nuevo.', volver, status=500)

        if es_ajax():
            return jsonify({'success': True, 'id': producto.id, 'nombre': producto.nombre})

        flash(f'Producto "{nombre}" agregado.', 'success')
        return redirect(volver)

    todos = stand.productos.order_by(Producto.activo.desc(), Producto.created_at.desc()).all()
    return render_template('stand/productos.html', stand=stand, productos=todos)


@stand_bp.route('/<codigo>/productos/<int:producto_id>/editar', methods=['POST'])
def editar_producto(codigo, producto_id):
    stand = get_stand_or_404(codigo)
    volver = url_for('stand.productos', codigo=codigo)
    producto = Producto.query.filter_by(id=producto_id, stand_id=stand.id).first_or_404()
    try:
        nombre = request.form.get('nombre', '').strip()[:100]
        if nombre and nombre.lower() != producto.nombre.lower():
            otro = Producto.query.filter(Producto.stand_id == stand.id, Producto.id != producto.id,
                                         func.lower(Producto.nombre) == nombre.lower()).first()
            if otro:
                return error_respuesta(f'Ya existe otro producto llamado "{otro.nombre}".', volver, categoria='warning')
        if nombre:
            producto.nombre = nombre

        precio = parse_monto(request.form.get('precio', ''))
        if precio is None or precio < 0:
            return error_respuesta('Escribe el precio solo con números (ej: 2500 o 2.500).', volver)
        producto.precio = precio

        stock_txt = request.form.get('stock', '').strip()
        if stock_txt == '':
            producto.stock = None
        else:
            stock_val = parse_monto(stock_txt)
            if stock_val is None or stock_val < 0:
                return error_respuesta('El stock debe ser un número (o déjalo vacío si no tiene límite).', volver)
            producto.stock = stock_val

        if 'foto' in request.files and request.files['foto'].filename:
            try:
                producto.foto = comprimir_imagen(request.files['foto'])
            except Exception:
                logging.exception('Error procesando foto de producto')
                db.session.rollback()
                return error_respuesta('No se pudo leer la foto. Prueba con otra o súbela como JPG/PNG.', volver)

        db.session.commit()
    except Exception:
        db.session.rollback()
        logging.exception('Error editando producto')
        return error_respuesta('No se pudo guardar el cambio. Revisa tu conexión e intenta de nuevo.', volver, status=500)

    if es_ajax():
        return jsonify({'success': True})
    flash(f'Producto "{producto.nombre}" actualizado.', 'success')
    return redirect(volver)


@stand_bp.route('/<codigo>/productos/<int:producto_id>/toggle', methods=['POST'])
def toggle_producto(codigo, producto_id):
    stand = get_stand_or_404(codigo)
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    try:
        producto = Producto.query.filter_by(id=producto_id, stand_id=stand.id).first_or_404()
        producto.activo = not producto.activo
        db.session.commit()

        if is_ajax:
            return jsonify({'success': True, 'activo': producto.activo})

        estado = "activado" if producto.activo else "desactivado"
        flash(f'Producto "{producto.nombre}" {estado}.', 'info')
        return redirect(url_for('stand.productos', codigo=codigo))
    except Exception as e:
        db.session.rollback()
        if is_ajax:
            return jsonify({'success': False, 'error': str(e)}), 500
        flash(f'Error: {e}', 'danger')
        return redirect(url_for('stand.productos', codigo=codigo))


@stand_bp.route('/<codigo>/productos/<int:producto_id>/eliminar', methods=['POST'])
def eliminar_producto(codigo, producto_id):
    stand = get_stand_or_404(codigo)
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    try:
        producto = Producto.query.filter_by(id=producto_id, stand_id=stand.id).first_or_404()
        nombre = producto.nombre
        db.session.delete(producto)
        db.session.commit()

        if is_ajax:
            return jsonify({'success': True})

        flash(f'Producto "{nombre}" eliminado.', 'info')
        return redirect(url_for('stand.productos', codigo=codigo))
    except Exception as e:
        db.session.rollback()
        if is_ajax:
            return jsonify({'success': False, 'error': str(e)}), 500
        flash(f'Error al eliminar producto: {e}', 'danger')
        return redirect(url_for('stand.productos', codigo=codigo))


@stand_bp.route('/<codigo>/promociones', methods=['GET', 'POST'])
def promociones(codigo):
    stand = get_stand_or_404(codigo)
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

    if request.method == 'POST':
        producto_id = request.form.get('producto_id', type=int)
        cantidad = request.form.get('cantidad', type=int)
        precio_promocion = parse_monto(request.form.get('precio_promocion'))

        if not producto_id or not cantidad or precio_promocion is None:
            msg = 'Debe seleccionar producto, cantidad y precio.'
            if is_ajax:
                return jsonify({'success': False, 'error': msg}), 400
            flash(msg, 'danger')
            return redirect(url_for('stand.promociones', codigo=codigo))

        producto = Producto.query.filter_by(id=producto_id, stand_id=stand.id, activo=True).first()
        if not producto:
            msg = 'Producto no encontrado.'
            if is_ajax:
                return jsonify({'success': False, 'error': msg}), 400
            flash(msg, 'danger')
            return redirect(url_for('stand.promociones', codigo=codigo))

        if cantidad < 2:
            msg = 'La cantidad debe ser al menos 2.'
            if is_ajax:
                return jsonify({'success': False, 'error': msg}), 400
            flash(msg, 'danger')
            return redirect(url_for('stand.promociones', codigo=codigo))

        # Check no duplicate active promo for same product
        existente = Promocion.query.filter_by(stand_id=stand.id, producto_id=producto_id, activa=True).first()
        if existente:
            msg = f'Ya existe una promo activa para "{producto.nombre}".'
            if is_ajax:
                return jsonify({'success': False, 'error': msg}), 400
            flash(msg, 'warning')
            return redirect(url_for('stand.promociones', codigo=codigo))

        nombre = f"{cantidad} {producto.nombre} x ${precio_promocion:,}"
        descripcion = request.form.get('descripcion', '').strip()

        promo = Promocion(stand_id=stand.id, nombre=nombre, descripcion=descripcion,
                          producto_id=producto_id, cantidad=cantidad, precio_promocion=precio_promocion)
        db.session.add(promo)
        db.session.commit()

        if is_ajax:
            return jsonify({'success': True, 'id': promo.id, 'nombre': promo.nombre})

        flash(f'Promoción "{nombre}" creada.', 'success')
        return redirect(url_for('stand.promociones', codigo=codigo))

    todas = stand.promociones.order_by(Promocion.activa.desc(), Promocion.created_at.desc()).all()
    productos_activos = stand.productos.filter_by(activo=True).order_by(Producto.nombre).all()
    return render_template('stand/promociones.html', stand=stand, promociones=todas, productos=productos_activos)


@stand_bp.route('/<codigo>/promociones/<int:promo_id>/toggle', methods=['POST'])
def toggle_promocion(codigo, promo_id):
    stand = get_stand_or_404(codigo)
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    try:
        promo = Promocion.query.filter_by(id=promo_id, stand_id=stand.id).first_or_404()
        promo.activa = not promo.activa
        db.session.commit()

        if is_ajax:
            return jsonify({'success': True, 'activa': promo.activa})

        estado = "activada" if promo.activa else "desactivada"
        flash(f'Promoción "{promo.nombre}" {estado}.', 'info')
        return redirect(url_for('stand.promociones', codigo=codigo))
    except Exception as e:
        db.session.rollback()
        if is_ajax:
            return jsonify({'success': False, 'error': str(e)}), 500
        flash(f'Error: {e}', 'danger')
        return redirect(url_for('stand.promociones', codigo=codigo))


@stand_bp.route('/<codigo>/promociones/<int:promo_id>/eliminar', methods=['POST'])
def eliminar_promocion(codigo, promo_id):
    stand = get_stand_or_404(codigo)
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    try:
        promo = Promocion.query.filter_by(id=promo_id, stand_id=stand.id).first_or_404()
        db.session.delete(promo)
        db.session.commit()

        if is_ajax:
            return jsonify({'success': True})

        flash(f'Promoción eliminada.', 'info')
        return redirect(url_for('stand.promociones', codigo=codigo))
    except Exception as e:
        db.session.rollback()
        if is_ajax:
            return jsonify({'success': False, 'error': str(e)}), 500
        flash(f'Error al eliminar promoción: {e}', 'danger')
        return redirect(url_for('stand.promociones', codigo=codigo))


@stand_bp.route('/<codigo>/productos/partial')
def productos_partial(codigo):
    """Return partial HTML for products list (AJAX refresh)."""
    stand = get_stand_or_404(codigo)
    try:
        todos = stand.productos.order_by(Producto.activo.desc(), Producto.created_at.desc()).all()
        return render_template('stand/_productos_partial.html', stand=stand, productos=todos)
    except Exception as e:
        logging.exception('Error al cargar productos partial')
        return f'<div class="alert alert-danger">Error al cargar productos: {e}</div>'


@stand_bp.route('/<codigo>/promociones/partial')
def promociones_partial(codigo):
    """Return partial HTML for promotions list (AJAX refresh)."""
    stand = get_stand_or_404(codigo)
    try:
        todas = stand.promociones.order_by(Promocion.activa.desc(), Promocion.created_at.desc()).all()
        productos_activos = stand.productos.filter_by(activo=True).order_by(Producto.nombre).all()
        return render_template('stand/_promociones_partial.html', stand=stand, promociones=todas, productos=productos_activos)
    except Exception as e:
        logging.exception('Error al cargar promociones partial')
        return f'<div class="alert alert-danger">Error al cargar promociones: {e}</div>'


@stand_bp.route('/<codigo>/integrantes', methods=['GET', 'POST'])
def integrantes(codigo):
    stand = get_stand_or_404(codigo)

    if request.method == 'POST':
        nombre = request.form.get('nombre', '').strip()
        telefono = request.form.get('telefono', '').strip()

        if not nombre:
            flash('El nombre es obligatorio.', 'danger')
            return redirect(url_for('stand.integrantes', codigo=codigo))

        try:
            integrante = Integrante(stand_id=stand.id, nombre=nombre, telefono=telefono or None)
            db.session.add(integrante)
            db.session.commit()
            flash(f'Integrante "{nombre}" agregado.', 'success')
        except Exception as e:
            db.session.rollback()
            flash(f'Error al agregar integrante: {e}', 'danger')
        return redirect(url_for('stand.integrantes', codigo=codigo))

    try:
        todos = stand.integrantes.order_by(Integrante.activo.desc(), Integrante.nombre).all()
        return render_template('stand/integrantes.html', stand=stand, integrantes=todos)
    except Exception as e:
        logging.exception('Error al cargar integrantes')
        flash(f'Error al cargar integrantes: {e}', 'danger')
        return redirect(url_for('stand.dashboard', codigo=codigo))


@stand_bp.route('/<codigo>/integrantes/<int:integrante_id>/editar', methods=['POST'])
def editar_integrante(codigo, integrante_id):
    stand = get_stand_or_404(codigo)
    try:
        integrante = Integrante.query.filter_by(id=integrante_id, stand_id=stand.id).first_or_404()

        nombre = request.form.get('nombre', '').strip()
        telefono = request.form.get('telefono', '').strip()

        if nombre:
            integrante.nombre = nombre
        integrante.telefono = telefono or None
        db.session.commit()
        flash(f'Integrante actualizado.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al editar integrante: {e}', 'danger')
    return redirect(url_for('stand.integrantes', codigo=codigo))


@stand_bp.route('/<codigo>/integrantes/<int:integrante_id>/toggle', methods=['POST'])
def toggle_integrante(codigo, integrante_id):
    stand = get_stand_or_404(codigo)
    try:
        integrante = Integrante.query.filter_by(id=integrante_id, stand_id=stand.id).first_or_404()
        integrante.activo = not integrante.activo
        db.session.commit()
        estado = "activado" if integrante.activo else "desactivado"
        flash(f'Integrante "{integrante.nombre}" {estado}.', 'info')
    except Exception as e:
        db.session.rollback()
        flash(f'Error: {e}', 'danger')
    return redirect(url_for('stand.integrantes', codigo=codigo))


@stand_bp.route('/<codigo>/reset-ventas', methods=['POST'])
def reset_ventas(codigo):
    """Elimina todas las ventas, sesiones y registros asociados del stand.
    Conserva productos, promociones e integrantes."""
    stand = get_stand_or_404(codigo)
    try:
        # Get IDs for cascade delete
        venta_ids = [v.id for v in Venta.query.filter_by(stand_id=stand.id).all()]
        sesion_ids = [s.id for s in SesionVenta.query.filter_by(stand_id=stand.id).all()]

        # Delete in correct order (children first)
        if venta_ids:
            DetalleVenta.query.filter(DetalleVenta.venta_id.in_(venta_ids)).delete(synchronize_session=False)
        if sesion_ids:
            SesionIntegrante.query.filter(SesionIntegrante.sesion_id.in_(sesion_ids)).delete(synchronize_session=False)
        if venta_ids:
            Venta.query.filter(Venta.id.in_(venta_ids)).delete(synchronize_session=False)
        if sesion_ids:
            SesionVenta.query.filter(SesionVenta.id.in_(sesion_ids)).delete(synchronize_session=False)

        db.session.commit()
        flash('Todas las ventas y sesiones han sido eliminadas.', 'success')
    except Exception as e:
        db.session.rollback()
        logging.exception('Error al resetear ventas')
        flash(f'Error al resetear ventas: {e}', 'danger')
    return redirect(url_for('stand.dashboard', codigo=codigo))
