from datetime import datetime, timezone
from app import db


class Stand(db.Model):
    __tablename__ = 'stands'

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(100), nullable=False)
    foto = db.Column(db.Text)
    codigo_acceso = db.Column(db.String(10), unique=True, nullable=False)
    inversion = db.Column(db.Integer, default=0)
    activo = db.Column(db.Boolean, default=True)
    client_token = db.Column(db.String(64), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    productos = db.relationship('Producto', backref='stand', lazy='dynamic')
    promociones = db.relationship('Promocion', backref='stand', lazy='dynamic')
    ventas = db.relationship('Venta', backref='stand', lazy='dynamic')
    integrantes = db.relationship('Integrante', backref='stand', lazy='dynamic')
    sesiones = db.relationship('SesionVenta', backref='stand', lazy='dynamic')


class Producto(db.Model):
    __tablename__ = 'productos'

    id = db.Column(db.Integer, primary_key=True)
    stand_id = db.Column(db.Integer, db.ForeignKey('stands.id'), nullable=False)
    nombre = db.Column(db.String(100), nullable=False)
    precio = db.Column(db.Integer, nullable=False)
    stock = db.Column(db.Integer, nullable=True)  # NULL = sin limite de stock
    foto = db.Column(db.Text)
    activo = db.Column(db.Boolean, default=True)
    client_token = db.Column(db.String(64), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    @property
    def stock_vendido(self):
        """Cantidad total vendida de este producto."""
        from sqlalchemy import func
        result = db.session.query(func.coalesce(func.sum(DetalleVenta.cantidad), 0)).filter_by(producto_id=self.id).scalar()
        return result

    @property
    def stock_disponible(self):
        """Stock restante. None si no tiene limite."""
        if self.stock is None:
            return None
        return max(0, self.stock - self.stock_vendido)


class Promocion(db.Model):
    __tablename__ = 'promociones'

    id = db.Column(db.Integer, primary_key=True)
    stand_id = db.Column(db.Integer, db.ForeignKey('stands.id'), nullable=False)
    nombre = db.Column(db.String(150), nullable=False)
    descripcion = db.Column(db.Text)
    producto_id = db.Column(db.Integer, db.ForeignKey('productos.id', ondelete='CASCADE'), nullable=True)
    cantidad = db.Column(db.Integer, nullable=True)
    precio_promocion = db.Column(db.Integer, nullable=True)
    activa = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    producto = db.relationship('Producto', lazy='select')


class Venta(db.Model):
    __tablename__ = 'ventas'

    id = db.Column(db.Integer, primary_key=True)
    stand_id = db.Column(db.Integer, db.ForeignKey('stands.id'), nullable=False)
    sesion_id = db.Column(db.Integer, db.ForeignKey('sesiones_venta.id'), nullable=True)
    numero_orden = db.Column(db.Integer, nullable=False)
    cliente_nombre = db.Column(db.String(100))
    metodo_pago = db.Column(db.String(20), default='efectivo')
    estado_pago = db.Column(db.String(20), default='pendiente')
    monto_pagado = db.Column(db.Integer, default=0)
    total_original = db.Column(db.Integer, nullable=False)
    total_final = db.Column(db.Integer, nullable=False)
    estado_entrega = db.Column(db.String(20), default='pendiente')
    notas = db.Column(db.Text)
    client_token = db.Column(db.String(64), nullable=True, index=True)  # evita ventas duplicadas por doble toque o reintento
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    detalles = db.relationship('DetalleVenta', backref='venta', lazy='select')


class DetalleVenta(db.Model):
    __tablename__ = 'detalle_venta'

    id = db.Column(db.Integer, primary_key=True)
    venta_id = db.Column(db.Integer, db.ForeignKey('ventas.id'), nullable=False)
    producto_id = db.Column(db.Integer, db.ForeignKey('productos.id', ondelete='SET NULL'), nullable=True)
    nombre_producto = db.Column(db.String(100), nullable=False)
    cantidad = db.Column(db.Integer, nullable=False)
    precio_unitario = db.Column(db.Integer, nullable=False)
    subtotal = db.Column(db.Integer, nullable=False)
    promocion_id = db.Column(db.Integer, db.ForeignKey('promociones.id', ondelete='SET NULL'), nullable=True)
    promocion_texto = db.Column(db.String(150), nullable=True)

    producto = db.relationship('Producto', lazy='select')


class Integrante(db.Model):
    __tablename__ = 'integrantes'

    id = db.Column(db.Integer, primary_key=True)
    stand_id = db.Column(db.Integer, db.ForeignKey('stands.id'), nullable=False)
    nombre = db.Column(db.String(100), nullable=False)
    telefono = db.Column(db.String(20))
    activo = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))


class SesionVenta(db.Model):
    __tablename__ = 'sesiones_venta'

    id = db.Column(db.Integer, primary_key=True)
    stand_id = db.Column(db.Integer, db.ForeignKey('stands.id'), nullable=False)
    fecha = db.Column(db.Date, nullable=False)
    nombre = db.Column(db.String(100))
    estado = db.Column(db.String(20), default='programada')
    inversion = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    integrantes = db.relationship('SesionIntegrante', backref='sesion', lazy='select')
    ventas = db.relationship('Venta', backref='sesion', lazy='dynamic')


class SesionIntegrante(db.Model):
    __tablename__ = 'sesion_integrantes'

    id = db.Column(db.Integer, primary_key=True)
    sesion_id = db.Column(db.Integer, db.ForeignKey('sesiones_venta.id'), nullable=False)
    integrante_id = db.Column(db.Integer, db.ForeignKey('integrantes.id'), nullable=False)
    rol = db.Column(db.String(30), nullable=False)
    comentario = db.Column(db.String(200), nullable=True)

    integrante = db.relationship('Integrante', lazy='select')


# ============================================================
# ACTIVIDADES: Torneo de Ping Pong, Juego Inflable y Rifa
# ============================================================

class ActividadConfig(db.Model):
    """Configuracion de actividades por stand (cuotas y nombres)."""
    __tablename__ = 'actividad_config'

    id = db.Column(db.Integer, primary_key=True)
    stand_id = db.Column(db.Integer, db.ForeignKey('stands.id'), nullable=False, unique=True)
    cuota_torneo = db.Column(db.Integer, default=1000)
    cuota_inflable = db.Column(db.Integer, default=1000)
    cuota_rifa = db.Column(db.Integer, default=1000)
    torneo_nombre = db.Column(db.String(100), default='Torneo de Ping Pong')
    version = db.Column(db.Integer, default=0)  # sube con cada cambio: los celulares se actualizan solos
    # Datos de transferencia (los ingresa el usuario en la app; no van en el codigo)
    pago_titular = db.Column(db.String(120))
    pago_rut = db.Column(db.String(20))
    pago_banco = db.Column(db.String(60))
    pago_tipo_cuenta = db.Column(db.String(40))
    pago_numero = db.Column(db.String(40))
    pago_email = db.Column(db.String(120))

    @property
    def datos_pago(self):
        campos = [('Nombre', self.pago_titular), ('RUT', self.pago_rut), ('Banco', self.pago_banco),
                  ('Tipo de cuenta', self.pago_tipo_cuenta), ('N° de cuenta', self.pago_numero),
                  ('Correo', self.pago_email)]
        return [(k, v) for k, v in campos if v]

    @property
    def texto_pago(self):
        return 'Datos de transferencia\n' + '\n'.join(f'{k}: {v}' for k, v in self.datos_pago)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    def cuota(self, tipo):
        return {
            'torneo': self.cuota_torneo,
            'inflable': self.cuota_inflable,
            'rifa': self.cuota_rifa,
        }.get(tipo) or 0


class ActividadRegistro(db.Model):
    """Persona inscrita en una actividad (torneo / inflable / rifa)."""
    __tablename__ = 'actividad_registros'

    id = db.Column(db.Integer, primary_key=True)
    stand_id = db.Column(db.Integer, db.ForeignKey('stands.id'), nullable=False)
    tipo = db.Column(db.String(20), nullable=False)  # torneo | inflable | rifa
    nombre = db.Column(db.String(100), nullable=False)
    descripcion = db.Column(db.String(200))
    cantidad = db.Column(db.Integer, default=1)  # entradas o numeros de rifa
    monto = db.Column(db.Integer, default=1000)  # total a pagar
    estado_pago = db.Column(db.String(20), default='pendiente')  # pendiente | pagado
    metodo_pago = db.Column(db.String(20), nullable=True)  # efectivo | transferencia
    pagado_at = db.Column(db.DateTime, nullable=True)
    client_token = db.Column(db.String(64), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    @property
    def pagado(self):
        return self.estado_pago == 'pagado'


class TorneoPartido(db.Model):
    """Enfrentamiento de la llave del torneo de ping pong."""
    __tablename__ = 'torneo_partidos'

    id = db.Column(db.Integer, primary_key=True)
    stand_id = db.Column(db.Integer, db.ForeignKey('stands.id'), nullable=False)
    ronda = db.Column(db.Integer, nullable=False)  # 1 = primera ronda
    posicion = db.Column(db.Integer, nullable=False)  # indice dentro de la ronda
    numero = db.Column(db.Integer, nullable=False)  # numero visible de partido
    jugador1_id = db.Column(db.Integer, db.ForeignKey('actividad_registros.id', ondelete='SET NULL'), nullable=True)
    jugador2_id = db.Column(db.Integer, db.ForeignKey('actividad_registros.id', ondelete='SET NULL'), nullable=True)
    puntos1 = db.Column(db.Integer, default=0)
    puntos2 = db.Column(db.Integer, default=0)
    ganador_id = db.Column(db.Integer, db.ForeignKey('actividad_registros.id', ondelete='SET NULL'), nullable=True)
    es_bye = db.Column(db.Boolean, default=False)  # pasa directo (sin rival)
    walkover = db.Column(db.Boolean, default=False)  # el perdedor no se presento (W.O.)
    estado = db.Column(db.String(20), default='pendiente')  # pendiente | finalizado
    finalizado_at = db.Column(db.DateTime, nullable=True)

    jugador1 = db.relationship('ActividadRegistro', foreign_keys=[jugador1_id], lazy='joined')
    jugador2 = db.relationship('ActividadRegistro', foreign_keys=[jugador2_id], lazy='joined')
    ganador = db.relationship('ActividadRegistro', foreign_keys=[ganador_id], lazy='joined')


class RifaPremio(db.Model):
    __tablename__ = 'rifa_premios'

    id = db.Column(db.Integer, primary_key=True)
    stand_id = db.Column(db.Integer, db.ForeignKey('stands.id'), nullable=False)
    nombre = db.Column(db.String(150), nullable=False)
    orden = db.Column(db.Integer, default=1)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))


class RifaSorteo(db.Model):
    """Historial de sorteos de la rifa. Nunca se borra; se puede anular."""
    __tablename__ = 'rifa_sorteos'

    id = db.Column(db.Integer, primary_key=True)
    stand_id = db.Column(db.Integer, db.ForeignKey('stands.id'), nullable=False)
    premio_id = db.Column(db.Integer, db.ForeignKey('rifa_premios.id', ondelete='SET NULL'), nullable=True)
    premio_nombre = db.Column(db.String(150), nullable=False)
    registro_id = db.Column(db.Integer, db.ForeignKey('actividad_registros.id', ondelete='SET NULL'), nullable=True)
    ganador_nombre = db.Column(db.String(100), nullable=False)
    ganador_descripcion = db.Column(db.String(200))
    participantes_en_sorteo = db.Column(db.Integer, default=0)
    numeros_en_sorteo = db.Column(db.Integer, default=0)
    anulado = db.Column(db.Boolean, default=False)
    motivo_anulacion = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
