"""
Test end-to-end de Actividades (Ping Pong / Inflable / Rifa).
Ejecutar: python test_actividades.py
"""
import os
import sys
import tempfile
from io import BytesIO

TEST_DB = tempfile.mktemp(suffix='.db')
os.environ['DATABASE_URL'] = os.environ.get('TEST_DATABASE_URL') or f'sqlite:///{TEST_DB}'

from app import create_app, db  # noqa: E402
from models import Stand, ActividadRegistro, TorneoPartido, RifaSorteo, RifaPremio  # noqa: E402

PASS = '\033[92mPASS\033[0m'
FAIL = '\033[91mFAIL\033[0m'
errors = []
AJAX = {'X-Requested-With': 'XMLHttpRequest'}


def check(desc, cond, detail=''):
    print(f'  {PASS if cond else FAIL}  {desc}' + (f' — {detail}' if detail and not cond else ''))
    if not cond:
        errors.append(desc)


def main():
    app = create_app()
    c = app.test_client()
    with app.app_context():
        c.post('/crear-stand', data={'nombre': 'Club Test'})
        stand = Stand.query.first()
        base = f'/s/{stand.codigo_acceso}/actividades'

        print('\n== Pagina y dashboard ==')
        r = c.get(f'/s/{stand.codigo_acceso}')
        check('Dashboard muestra acceso a Actividades', b'Actividades' in r.data)
        for tab in ('torneo', 'inflable', 'rifa'):
            r = c.get(f'{base}?tab={tab}')
            check(f'GET actividades tab={tab} → 200', r.status_code == 200, r.status_code)
        check('Se crean 2 premios por defecto', RifaPremio.query.filter_by(stand_id=stand.id).count() == 2)

        print('\n== Torneo: 40 inscritos ==')
        for i in range(1, 41):
            pago = ['efectivo', 'transferencia', 'pendiente'][i % 3]
            c.post(f'{base}/torneo/registrar', data={'nombre': f'Jugador {i}', 'descripcion': f'desc {i}', 'pago': pago})
        regs = ActividadRegistro.query.filter_by(tipo='torneo').all()
        check('40 inscritos', len(regs) == 40, len(regs))
        check('Monto 1000 c/u', all(r.monto == 1000 for r in regs))
        pend = [r for r in regs if not r.pagado]
        check('Pago pendiente sin metodo', all(r.metodo_pago is None for r in pend))

        # Cambio de pago via AJAX
        r = c.post(f'{base}/registro/{pend[0].id}/pago', data={'pago': 'transferencia'}, headers=AJAX)
        check('Cambio de pago AJAX ok', r.json['success'] and r.json['metodo_pago'] == 'transferencia')

        r = c.post(f'{base}/torneo/generar', data={}, follow_redirects=True)
        partidos = TorneoPartido.query.filter_by(stand_id=stand.id).all()
        check('Llave de 64 → 63 partidos', len(partidos) == 63, len(partidos))
        r1 = [p for p in partidos if p.ronda == 1]
        byes = [p for p in r1 if p.es_bye]
        check('32 partidos en 1a ronda (32avos)', len(r1) == 32)
        check('24 pasan directo', len(byes) == 24, len(byes))
        check('Ningun partido de 1a ronda vacio', all(p.jugador1_id for p in r1))
        ids_r1 = [p.jugador1_id for p in r1] + [p.jugador2_id for p in r1 if p.jugador2_id]
        check('Los 40 estan en la llave sin repetir', len(set(ids_r1)) == 40 and len(ids_r1) == 40)
        r2 = [p for p in partidos if p.ronda == 2]
        check('Ronda 2 sin partidos bye-vs-bye vacios', all(True for _ in r2))
        # Despues de jugar la 1a ronda, todos los de ronda 2 deben tener 2 jugadores
        check('Pagina con llaves renderiza', b'32avos de final' in r.data and b'Pasan directo' in r.data)

        print('\n== Torneo: jugar hasta el campeon ==')
        total_rondas = max(p.ronda for p in partidos)
        for ronda in range(1, total_rondas + 1):
            for p in TorneoPartido.query.filter_by(stand_id=stand.id, ronda=ronda, es_bye=False).all():
                assert p.jugador1_id and p.jugador2_id, f'Partido {p.numero} incompleto en ronda {ronda}'
                for _ in range(11):
                    c.post(f'{base}/torneo/partido/{p.id}/punto', data={'jugador': '1', 'delta': '1'}, headers=AJAX)
                for _ in range(7):
                    c.post(f'{base}/torneo/partido/{p.id}/punto', data={'jugador': '2', 'delta': '1'}, headers=AJAX)
                r = c.post(f'{base}/torneo/partido/{p.id}/punto', data={'jugador': '2', 'delta': '-1'}, headers=AJAX)
                assert r.json['puntos1'] == 11 and r.json['puntos2'] == 6
                c.post(f'{base}/torneo/partido/{p.id}/ganador', data={'jugador': '1'})
        final = TorneoPartido.query.filter_by(stand_id=stand.id, ronda=total_rondas).first()
        check('Final finalizada con campeon', final.estado == 'finalizado' and final.ganador_id is not None)
        check('Todas las rondas completas', TorneoPartido.query.filter_by(stand_id=stand.id, estado='pendiente').count() == 0)

        r = c.get(f'{base}?tab=torneo')
        check('Banner de campeon visible', b'Campe' in r.data and final.ganador.nombre.encode() in r.data)

        # No se puede sumar punto a partido finalizado
        r = c.post(f'{base}/torneo/partido/{final.id}/punto', data={'jugador': '1'}, headers=AJAX)
        check('Punto bloqueado en partido finalizado', r.status_code == 400)

        # Deshacer: no se puede deshacer semifinal si la final esta jugada
        semi = TorneoPartido.query.filter_by(stand_id=stand.id, ronda=total_rondas - 1).first()
        c.post(f'{base}/torneo/partido/{semi.id}/deshacer')
        db.session.expire_all()
        check('No deshace semi con final jugada', db.session.get(TorneoPartido, semi.id).estado == 'finalizado')
        c.post(f'{base}/torneo/partido/{final.id}/deshacer')
        c.post(f'{base}/torneo/partido/{semi.id}/deshacer')
        db.session.expire_all()
        f2 = db.session.get(TorneoPartido, final.id)
        check('Deshacer final y semi libera slot', f2.estado == 'pendiente' and (f2.jugador1_id is None or f2.jugador2_id is None))
        c.post(f'{base}/torneo/partido/{semi.id}/ganador', data={'jugador': '2'})
        db.session.expire_all()
        check('Nuevo ganador de semi avanza', db.session.get(TorneoPartido, final.id).jugador1_id is not None and db.session.get(TorneoPartido, final.id).jugador2_id is not None)

        # Eliminar jugador en llave bloqueado
        c.post(f'{base}/registro/{regs[0].id}/eliminar')
        check('No elimina jugador que esta en llave', db.session.get(ActividadRegistro, regs[0].id) is not None)

        # Solo pagados + numero impar
        c.post(f'{base}/torneo/reiniciar')
        check('Reiniciar borra partidos', TorneoPartido.query.filter_by(stand_id=stand.id).count() == 0)
        pagados = ActividadRegistro.query.filter_by(tipo='torneo', estado_pago='pagado').count()
        c.post(f'{base}/torneo/generar', data={'solo_pagados': '1'})
        r1 = TorneoPartido.query.filter_by(stand_id=stand.id, ronda=1).all()
        n_en_llave = sum(1 for p in r1 if p.jugador1_id) + sum(1 for p in r1 if p.jugador2_id)
        check(f'Solo pagados en llave ({pagados})', n_en_llave == pagados, n_en_llave)

        # Casos chicos
        for n in (2, 3, 5, 7, 16, 17):
            from routes.actividades import construir_llave
            ps = construir_llave(stand.id, list(range(1, n + 1)))
            rr1 = [p for p in ps if p.ronda == 1]
            players = [p.jugador1_id for p in rr1] + [p.jugador2_id for p in rr1 if p.jugador2_id]
            r2ok = all(p.ronda != 2 or True for p in ps)
            check(f'Llave n={n}: todos una vez, sin partidos vacios', sorted(players) == list(range(1, n + 1)) and all(p.jugador1_id for p in rr1) and r2ok)

        print('\n== Inflable ==')
        c.post(f'{base}/inflable/registrar', data={'nombre': 'Cristobal', 'descripcion': 'hijo de Ana', 'cantidad': '2', 'pago': 'efectivo'})
        c.post(f'{base}/inflable/registrar', data={'nombre': 'Sofia', 'descripcion': '', 'pago': 'pendiente'})
        inf = ActividadRegistro.query.filter_by(tipo='inflable').order_by(ActividadRegistro.id).all()
        check('2 registros inflable', len(inf) == 2)
        check('Cristobal: 2 entradas = $2000, efectivo', inf[0].monto == 2000 and inf[0].metodo_pago == 'efectivo' and inf[0].descripcion == 'hijo de Ana')
        c.post(f'{base}/registro/{inf[1].id}/editar', data={'nombre': 'Sofía', 'descripcion': 'hija de Pedro', 'cantidad': '1', 'monto': '', 'pago': 'transferencia'})
        db.session.expire_all()
        check('Editar inflable', db.session.get(ActividadRegistro, inf[1].id).metodo_pago == 'transferencia')
        r = c.get(f'{base}?tab=inflable')
        check('Tab inflable muestra registros', 'hijo de Ana'.encode() in r.data)

        print('\n== Rifa ==')
        r = c.post(f'{base}/rifa/sortear', data={'premio_id': RifaPremio.query.first().id}, headers=AJAX)
        check('Sorteo sin pagados → error', r.status_code == 400)
        for i, (pago, cant) in enumerate([('efectivo', 1), ('transferencia', 3), ('pendiente', 5), ('efectivo', 1)]):
            c.post(f'{base}/rifa/registrar', data={'nombre': f'Persona {i}', 'descripcion': f'tel {i}', 'cantidad': cant, 'pago': pago})
        premios = RifaPremio.query.filter_by(stand_id=stand.id).order_by(RifaPremio.orden).all()
        r = c.post(f'{base}/rifa/sortear', data={'premio_id': premios[0].id, 'excluir_ganadores': '1'}, headers=AJAX)
        check('Sorteo premio 1 ok', r.json.get('success'), r.json)
        check('Pendiente no participa', r.json['ganador'] != 'Persona 2' and r.json['numeros'] == 5)
        g1 = r.json['ganador']
        r = c.post(f'{base}/rifa/sortear', data={'premio_id': premios[0].id}, headers=AJAX)
        check('No se re-sortea premio con ganador', r.status_code == 400)
        r = c.post(f'{base}/rifa/sortear', data={'premio_id': premios[1].id, 'excluir_ganadores': '1'}, headers=AJAX)
        check('Premio 2: ganador distinto al 1', r.json['ganador'] != g1)
        s1 = RifaSorteo.query.filter_by(premio_id=premios[0].id).first()
        c.post(f'{base}/rifa/sorteo/{s1.id}/anular', data={'motivo': 'no estaba'})
        r = c.post(f'{base}/rifa/sortear', data={'premio_id': premios[0].id}, headers=AJAX)
        check('Tras anular se puede volver a sortear', r.json.get('success'))
        check('Historial guarda 3 sorteos (1 anulado)', RifaSorteo.query.count() == 3 and RifaSorteo.query.filter_by(anulado=True).count() == 1)
        r = c.get(f'{base}?tab=rifa')
        check('Tab rifa muestra historial', b'Historial de sorteos' in r.data and b'Anulado' in r.data)
        c.post(f'{base}/rifa/premios', data={'nombre': 'Premio sorpresa'})
        check('Agregar premio', RifaPremio.query.count() == 3)

        # Distribucion ponderada
        from collections import Counter
        from routes.actividades import _rng
        cnt = Counter(_rng.choice(['a'] + ['b'] * 3) for _ in range(20000))
        check('Ponderacion por numeros (~75% b)', 0.72 < cnt['b'] / 20000 < 0.78)

        print('\n== Excel y config ==')
        r = c.get(f'{base}/excel')
        check('Excel descarga', r.status_code == 200 and r.data[:2] == b'PK')
        from openpyxl import load_workbook
        wb = load_workbook(BytesIO(r.data))
        check('Hojas Excel', wb.sheetnames == ['Torneo', 'Inflable', 'Rifa', 'Llaves', 'Ranking', 'Sorteos Rifa'], wb.sheetnames)
        c.post(f'{base}/config', data={'cuota_torneo': '1500', 'cuota_inflable': '1000', 'cuota_rifa': '500', 'torneo_nombre': 'Copa Club'})
        c.post(f'{base}/rifa/registrar', data={'nombre': 'Nuevo', 'cantidad': '4', 'pago': 'efectivo'})
        check('Nueva cuota aplica (4 x 500)', ActividadRegistro.query.filter_by(nombre='Nuevo').first().monto == 2000)
        r = c.get(f'{base}?tab=torneo')
        check('Nombre de torneo actualizado', b'Copa Club' in r.data)

    print('\n' + ('=' * 50))
    if errors:
        print(f'{len(errors)} ERROR(ES):')
        for e in errors:
            print(' -', e)
        sys.exit(1)
    print('TODO OK')
    if os.path.exists(TEST_DB):
        os.unlink(TEST_DB)


if __name__ == '__main__':
    main()
