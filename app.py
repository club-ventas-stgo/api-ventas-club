import logging
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from flask import Flask, render_template
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from sqlalchemy import inspect, text
from dotenv import load_dotenv

logging.basicConfig(level=logging.INFO)

load_dotenv()

db = SQLAlchemy()
migrate = Migrate()


def create_app():
    app = Flask(__name__)
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    # Si SECRET_KEY no existe o viene vacia (pasaba en Render), Flask no puede
    # guardar sesiones ni mensajes flash y toda accion con aviso daba error 500.
    # En ese caso se deriva una clave estable y secreta desde DATABASE_URL.
    secret = (os.environ.get('SECRET_KEY') or '').strip()
    if not secret:
        import hashlib
        base = os.environ.get('DATABASE_URL') or 'ventas-club-local'
        secret = hashlib.sha256(('ventas-club-session::' + base).encode()).hexdigest()
    app.config['SECRET_KEY'] = secret
    app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', 'sqlite:///ventas_club.db')
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max upload

    # Fix Neon/Render postgres:// → postgresql://
    # Usar siempre psycopg2 (el driver instalado). SQLAlchemy 2.1 cambio el
    # driver por defecto de postgresql:// a psycopg 3, lo que botaba la app.
    uri = app.config['SQLALCHEMY_DATABASE_URI']
    if uri.startswith('postgres://'):
        uri = uri.replace('postgres://', 'postgresql+psycopg2://', 1)
    elif uri.startswith('postgresql://'):
        uri = uri.replace('postgresql://', 'postgresql+psycopg2://', 1)
    app.config['SQLALCHEMY_DATABASE_URI'] = uri

    # Conexiones a la base de datos resistentes: Neon corta las conexiones
    # inactivas y la primera peticion despues fallaba con "Error interno".
    # pool_pre_ping verifica la conexion antes de usarla y la renueva si murio.
    if uri.startswith('postgresql'):
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
            'pool_pre_ping': True,
            'pool_recycle': 240,
            'pool_size': 5,
            'max_overflow': 10,
            'pool_timeout': 20,
            'connect_args': {
                'connect_timeout': 10,
                'keepalives': 1,
                'keepalives_idle': 30,
                'keepalives_interval': 10,
                'keepalives_count': 5,
            },
        }
    else:
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {'pool_pre_ping': True}

    db.init_app(app)
    migrate.init_app(app, db)

    import models  # noqa: F401 - ensure models are loaded for migrations

    CHILE_TZ = ZoneInfo('America/Santiago')

    @app.template_filter('local_time')
    def local_time_filter(dt, fmt='%H:%M'):
        if dt is None:
            return ''
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(CHILE_TZ).strftime(fmt)

    @app.template_filter('local_date')
    def local_date_filter(dt, fmt='%Y-%m-%d'):
        if dt is None:
            return ''
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(CHILE_TZ).strftime(fmt)

    from routes.main import main_bp
    from routes.stand import stand_bp
    from routes.ventas import ventas_bp
    from routes.cocina import cocina_bp
    from routes.registros import registros_bp
    from routes.sesiones import sesiones_bp
    from routes.actividades import actividades_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(stand_bp)
    app.register_blueprint(ventas_bp)
    app.register_blueprint(cocina_bp)
    app.register_blueprint(registros_bp)
    app.register_blueprint(sesiones_bp)
    app.register_blueprint(actividades_bp)

    # Version de los archivos estaticos: cambia en cada deploy que los modifique,
    # asi el navegador y el service worker nunca usan un CSS antiguo.
    import hashlib as _hl
    def _asset_version():
        h = _hl.md5()
        for rel in ('css/styles.css', 'pwa/sw.js', 'js/app-core.js'):
            try:
                with open(os.path.join(app.static_folder, rel), 'rb') as fh:
                    h.update(fh.read())
            except OSError:
                pass
        return h.hexdigest()[:10]
    ASSET_V = _asset_version()

    @app.context_processor
    def _inject_asset_version():
        from routes.main import foto_url
        return {'asset_v': ASSET_V, 'foto_url': foto_url}

    # ---------- App instalable (PWA) ----------
    from flask import send_from_directory, make_response

    @app.route('/manifest.json')
    @app.route('/manifest.webmanifest')
    def pwa_manifest():
        resp = make_response(send_from_directory(os.path.join(app.static_folder, 'pwa'), 'manifest.json'))
        resp.headers['Content-Type'] = 'application/manifest+json'
        resp.headers['Cache-Control'] = 'no-cache'
        return resp

    @app.route('/sw.js')
    def pwa_service_worker():
        with open(os.path.join(app.static_folder, 'pwa', 'sw.js'), encoding='utf-8') as fh:
            js = fh.read().replace('__ASSET_V__', ASSET_V)
        resp = make_response(js)
        resp.headers['Content-Type'] = 'application/javascript'
        resp.headers['Cache-Control'] = 'no-cache'
        resp.headers['Service-Worker-Allowed'] = '/'
        return resp

    @app.route('/offline')
    def pwa_offline():
        return render_template('offline.html')

    @app.route('/favicon.ico')
    def favicon():
        return send_from_directory(os.path.join(app.static_folder, 'icons'), 'favicon-64.png', mimetype='image/png')

    @app.route('/api/ping')
    def ping():
        # Liviano: mantiene la app y la conexion a la base de datos activas
        try:
            db.session.execute(text('SELECT 1'))
            return {'ok': True}
        except Exception:
            db.session.rollback()
            return {'ok': False}, 503

    @app.route('/api/health')
    def health():
        try:
            inspector = inspect(db.engine)
            tables = inspector.get_table_names()
            db_info = {}
            for t in tables:
                cols = [c['name'] for c in inspector.get_columns(t)]
                db_info[t] = cols
            return {'status': 'ok', 'tables': db_info}
        except Exception as e:
            return {'status': 'error', 'error': str(e)}

    @app.errorhandler(413)
    def too_large(e):
        from flask import flash, redirect, request
        flash('El archivo es demasiado grande (max 16MB).', 'danger')
        return redirect(request.referrer or '/'), 302

    @app.errorhandler(500)
    def internal_error(e):
        import logging
        logging.exception('Internal Server Error: %s', e)
        try:
            db.session.rollback()
        except Exception:
            pass
        from flask import request, flash, redirect, jsonify
        try:
            # AJAX → JSON
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return jsonify({'success': False, 'error': 'Error interno del servidor.'}), 500
            # Regular → redirect with flash
            flash('Ocurrio un error interno. Por favor intenta de nuevo.', 'danger')
            referrer = request.referrer
            if referrer and referrer != request.url:
                return redirect(referrer)
            return redirect('/')
        except Exception:
            # Last resort - plain text response, never show raw HTML error
            from flask import make_response
            resp = make_response('Error interno. <a href="/">Volver al inicio</a>', 500)
            resp.headers['Content-Type'] = 'text/html'
            return resp

    @app.errorhandler(404)
    def not_found(e):
        from flask import request, jsonify
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'success': False, 'error': 'No encontrado.'}), 404
        try:
            return render_template('error.html', error_code=404,
                                   error_msg='La pagina que buscas no existe.'), 404
        except Exception:
            from flask import make_response
            resp = make_response('Pagina no encontrada. <a href="/">Volver al inicio</a>', 404)
            resp.headers['Content-Type'] = 'text/html'
            return resp

    with app.app_context():
        db.create_all()
        # Log created tables for debugging
        try:
            insp = inspect(db.engine)
            tables = insp.get_table_names()
            logging.info(f'DB tables after create_all: {tables}')
            for t in ('sesiones_venta', 'sesion_integrantes', 'integrantes', 'ventas'):
                if t in tables:
                    cols = [c['name'] for c in insp.get_columns(t)]
                    logging.info(f'  {t} columns: {cols}')
                else:
                    logging.warning(f'  TABLE MISSING: {t}')
        except Exception as e:
            logging.warning(f'Could not inspect DB: {e}')

        # Add missing columns to existing tables (db.create_all doesn't alter existing tables)
        _add_missing_columns(db)
        # Migrate en_preparacion -> pendiente (state removed)
        try:
            db.session.execute(text(
                "UPDATE ventas SET estado_entrega='pendiente' WHERE estado_entrega='en_preparacion'"
            ))
            db.session.commit()
        except Exception:
            db.session.rollback()

    return app


def _add_missing_columns(db):
    """Add columns that db.create_all() can't add to existing tables."""
    import logging
    inspector = inspect(db.engine)
    table_names = inspector.get_table_names()
    for table_name, model in db.Model.metadata.tables.items():
        if table_name not in table_names:
            continue
        existing_cols = {c['name'] for c in inspector.get_columns(table_name)}
        for col in model.columns:
            if col.name not in existing_cols:
                try:
                    col_type = col.type.compile(db.engine.dialect)
                    nullable = "NULL" if col.nullable else "NOT NULL"
                    default = ""
                    if col.default is not None and col.default.is_scalar:
                        val = col.default.arg
                        if isinstance(val, bool):
                            default = f" DEFAULT {'true' if val else 'false'}"
                        elif isinstance(val, str):
                            safe_val = val.replace("'", "''")
                            default = f" DEFAULT '{safe_val}'"
                        elif isinstance(val, (int, float)):
                            default = f" DEFAULT {val}"
                    sql = f'ALTER TABLE {table_name} ADD COLUMN {col.name} {col_type} {nullable}{default}'
                    logging.info(f'Adding missing column: {sql}')
                    db.session.execute(text(sql))
                    db.session.commit()
                except Exception as e:
                    db.session.rollback()
                    logging.warning(f'Could not add column {table_name}.{col.name}: {e}')


app = create_app()
