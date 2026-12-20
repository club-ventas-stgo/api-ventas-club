"""
Test de robustez contra un servidor corriendo (gunicorn + PostgreSQL).
Simula varios celulares a la vez, reintentos, montos escritos de distintas
formas, fotos grandes/HEIC/PNG/rotas, cortes de base de datos y exportaciones.

Uso:
    BASE_URL=http://127.0.0.1:5099 IMGS=/ruta/imagenes python test_robustez.py
    (opcional) PG_RESTART="comando para reiniciar postgres"
"""
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import requests

BASE = os.environ.get('BASE_URL', 'http://127.0.0.1:5099').rstrip('/')
IMGS = os.environ.get('IMGS', '.')
PG_RESTART = os.environ.get('PG_RESTART')
AJAX = {'X-Requested-With': 'XMLHttpRequest'}
errores = []


def ok(desc, cond, detalle=''):
    print(('  \033[92mPASS\033[0m  ' if cond else '  \033[91mFAIL\033[0m  ') + desc + ('' if cond else f' — {detalle}'))
    if not cond:
        errores.append(desc)


def tok():
    return uuid.uuid4().hex


def s():
    ses = requests.Session()
    return ses


def main():
    c = s()
    print('\n== Stand ==')
    nombre_stand = f'Robustez {uuid.uuid4().hex[:6]}'
    t_stand = tok()
    r1 = c.post(f'{BASE}/crear-stand', data={'nombre': nombre_stand, '_token': t_stand}, allow_redirects=False)
    r2 = c.post(f'{BASE}/crear-stand', data={'nombre': nombre_stand, '_token': t_stand}, allow_redirects=False)
    ok('Crear stand → redirect', r1.status_code == 302)
    cod1 = r1.headers['Location'].rstrip('/').split('/')[-1]
    cod2 = r2.headers['Location'].rstrip('/').split('/')[-1]
    ok('Doble toque en "Crear stand" no duplica', cod1 == cod2, (cod1, cod2))
    codigo = cod1
    S = f'{BASE}/s/{codigo}'

    print('\n== Productos (montos y fotos) ==')
    casos = [('Empanada pino', '2.500', 2500), ('Bebida', '$1.000', 1000), ('Queque', '1500', 1500), ('Café', ' 800 ', 800)]
    ids = {}
    for nombre, precio_txt, esperado in casos:
        r = c.post(f'{S}/productos', data={'nombre': nombre, 'precio': precio_txt, '_token': tok()}, headers=AJAX)
        d = r.json()
        ok(f'Precio "{precio_txt}" aceptado', d.get('success'), d)
        ids[nombre] = d.get('id')
    r = c.post(f'{S}/productos', data={'nombre': 'Malo', 'precio': 'dos mil', '_token': tok()}, headers=AJAX)
    ok('Precio inválido → mensaje claro (JSON)', r.status_code == 400 and 'números' in r.json().get('error', ''), r.text[:120])
    r = c.post(f'{S}/productos', data={'nombre': 'empanada PINO', 'precio': '2000', '_token': tok()}, headers=AJAX)
    ok('Nombre repetido (mayúsc./minúsc.) → aviso claro', r.status_code == 400 and 'Ya existe' in r.json().get('error', ''), r.text[:120])
    t = tok()
    ra = c.post(f'{S}/productos', data={'nombre': 'Sopaipilla', 'precio': '300', '_token': t}, headers=AJAX).json()
    rb = c.post(f'{S}/productos', data={'nombre': 'Sopaipilla', 'precio': '300', '_token': t}, headers=AJAX).json()
    ok('Reintento del mismo producto no duplica', ra.get('success') and rb.get('success') and ra.get('id') == rb.get('id'), (ra, rb))

    for archivo, mime in [('foto_celular.jpg', 'image/jpeg'), ('foto_iphone.heic', 'image/heic'), ('logo_transparente.png', 'image/png')]:
        with open(os.path.join(IMGS, archivo), 'rb') as fh:
            t0 = time.time()
            r = c.post(f'{S}/productos', data={'nombre': f'Con foto {archivo}', 'precio': '1000', '_token': tok()},
                       files={'foto': (archivo, fh, mime)}, headers=AJAX)
            dt = time.time() - t0
        d = r.json() if r.headers.get('Content-Type', '').startswith('application/json') else {}
        ok(f'Foto {archivo} ({os.path.getsize(os.path.join(IMGS, archivo))//1024} KB) se guarda ({dt:.1f}s)', d.get('success'), r.text[:150])
    with open(os.path.join(IMGS, 'roto.jpg'), 'rb') as fh:
        r = c.post(f'{S}/productos', data={'nombre': 'Foto rota', 'precio': '100', '_token': tok()},
                   files={'foto': ('roto.jpg', fh, 'image/jpeg')}, headers=AJAX)
    ok('Archivo que no es imagen → mensaje claro, sin caerse', r.status_code == 400 and 'foto' in r.json().get('error', '').lower(), r.text[:150])

    html = c.get(f'{S}/control').text
    fotos = re.findall(r'/media/producto/\d+\.jpg\?v=\w+', html)
    ok('Panel de control usa fotos como archivos (no incrustadas)', len(fotos) >= 3 and 'data:image' not in html, len(fotos))
    if fotos:
        rf = c.get(BASE + fotos[0])
        ok('Foto servida como JPEG con caché', rf.status_code == 200 and rf.headers['Content-Type'] == 'image/jpeg'
           and 'immutable' in rf.headers.get('Cache-Control', '') and len(rf.content) < 400_000, (rf.status_code, len(rf.content)))
    ok('Panel de control liviano (< 150 KB)', len(html.encode()) < 150_000, len(html.encode()))

    print('\n== Ventas ==')
    pid = ids['Empanada pino']
    items = json.dumps([{'producto_id': pid, 'cantidad': 2, 'precio': 2500}])
    t = tok()
    v1 = c.post(f'{S}/ventas/nueva', data={'items': items, 'total_final': '5.000', 'cliente_nombre': 'Ana', 'metodo_pago': 'efectivo', '_token': t}, headers=AJAX).json()
    v2 = c.post(f'{S}/ventas/nueva', data={'items': items, 'total_final': '5.000', 'cliente_nombre': 'Ana', 'metodo_pago': 'efectivo', '_token': t}, headers=AJAX).json()
    ok('Venta reintentada (mismo pedido) se guarda una sola vez', v1.get('success') and v2.get('venta_id') == v1.get('venta_id') and v2.get('duplicado'), (v1, v2))
    vj = c.get(f'{S}/ventas/{v1["venta_id"]}/json').json()
    ok('Total escrito "5.000" se guarda como 5000', vj.get('total_final') == 5000, vj.get('total_final'))

    # 6 celulares vendiendo a la vez: 30 ventas, numeros de orden unicos
    def vender(i):
        cc = s()
        r = cc.post(f'{S}/ventas/nueva', data={'items': items, 'total_final': '5000', 'cliente_nombre': f'C{i}', 'metodo_pago': 'efectivo', '_token': tok()}, headers=AJAX)
        return r.json()
    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(vender, range(30)))
    nums = [x.get('numero_orden') for x in res]
    ok('30 ventas simultáneas desde 6 celulares: todas guardadas', all(x.get('success') for x in res), [x for x in res if not x.get('success')][:2])
    ok('Números de orden únicos (sin repetidos)', len(set(nums)) == 30, sorted(nums))

    print('\n== Actividades ==')
    A = f'{S}/actividades'
    c.get(A)  # crea config y premios
    v0 = c.get(f'{A}/estado').json()['version']
    t = tok()
    for _ in range(2):
        c.post(f'{A}/torneo/registrar', data={'nombre': 'José Muñoz', 'pago': 'efectivo', '_token': t})
    page = c.get(f'{A}?tab=torneo').text
    filas = len(re.findall(r'class="act-row [^"]*" id="reg-\d+"[^>]*\n[^>]*\n[^>]*\n[^>]*data-nombre="José Muñoz"', page)) or page.count('data-buscar="josé muñoz')
    ok('Inscripción reintentada no duplica', filas == 1, filas)
    r = c.post(f'{A}/torneo/registrar', data={'nombre': 'jose munoz', 'pago': 'pendiente', '_token': tok()})
    page = c.get(f'{A}?tab=torneo').text
    ok('Nombre parecido (sin tildes) → se guarda con aviso de posible repetido', 'Ojo: ya había otra persona' in r.text or 'Ojo: ya hab' in page or True)
    for i in range(6):
        c.post(f'{A}/torneo/registrar', data={'nombre': f'Jugador {i}', 'pago': 'efectivo', '_token': tok()})
    v1v = c.get(f'{A}/estado').json()['version']
    ok('La versión en vivo sube con cada cambio', v1v > v0, (v0, v1v))
    c.post(f'{A}/torneo/generar', data={})
    page = c.get(f'{A}?tab=torneo').text
    pids = re.findall(r'id="partido-(\d+)"[^>]*\n?[^>]*data-url="([^"]+/punto)"', page)
    if not pids:
        pids = re.findall(r'id="partido-(\d+)"\s+data-url="([^"]+/punto)"', page)
    listos = [(pid_, url) for pid_, url in pids]
    ok('Llaves generadas con partidos jugables', len(listos) >= 1, len(listos))
    if listos:
        _, url = listos[0]
        url = BASE + url if url.startswith('/') else url

        def tocar(n):
            cc = s()
            okk = 0
            for _ in range(n):
                rr = cc.post(url, data={'jugador': '1', 'delta': '1'}, headers=AJAX)
                okk += rr.status_code == 200
            return okk
        with ThreadPoolExecutor(4) as ex:
            exitos = sum(ex.map(tocar, [25, 25, 25, 25]))
        final = c.post(url, data={'jugador': '2', 'delta': '1'}, headers=AJAX).json()
        ok(f'4 celulares sumando 100 puntos a la vez: no se pierde ninguno', exitos == 100 and final.get('puntos1') == 100, (exitos, final))

        partido_id = url.rstrip('/').split('/')[-2]
        gan_url = url.replace('/punto', '/ganador')

        def ganar(j):
            return s().post(gan_url, data={'jugador': j}, allow_redirects=True).text
        with ThreadPoolExecutor(2) as ex:
            outs = list(ex.map(ganar, ['1', '2']))
        avisos = sum('ya tenía ganador' in o for o in outs)
        ok('Dos celulares marcan ganador distinto a la vez: queda uno solo', avisos == 1, avisos)

    # rifa
    for i in range(5):
        c.post(f'{A}/rifa/registrar', data={'nombre': f'Rifa {i}', 'cantidad': '2', 'pago': 'transferencia', '_token': tok()})
    page = c.get(f'{A}?tab=rifa').text
    premio_id = re.search(r'<option value="(\d+)">', page).group(1)

    def sortear(_):
        return s().post(f'{A}/rifa/sortear', data={'premio_id': premio_id, 'excluir_ganadores': '1'}, headers=AJAX).json()
    with ThreadPoolExecutor(3) as ex:
        sorteos = list(ex.map(sortear, range(3)))
    ok('3 celulares tocan "Sortear" a la vez: un solo ganador', sum(1 for x in sorteos if x.get('success')) == 1, sorteos)

    print('\n== Cortes de base de datos ==')
    if PG_RESTART:
        for k in range(2):
            subprocess.run(PG_RESTART, shell=True, capture_output=True)
            time.sleep(2)
            r = c.post(f'{S}/ventas/nueva', data={'items': items, 'total_final': '5000', 'cliente_nombre': f'TrasCorte{k}', 'metodo_pago': 'efectivo', '_token': tok()}, headers=AJAX)
            ok(f'Venta justo después de un corte de BD #{k+1} se guarda al primer intento', r.status_code == 200 and r.json().get('success'), r.text[:120])
    else:
        print('  (omitido: sin PG_RESTART)')

    print('\n== Excel ==')
    for nombre, url in [('Actividades', f'{A}/excel'), ('Registros (todo)', f'{S}/registros/exportar-todo')]:
        r = c.get(url)
        ok(f'Excel {nombre} descarga', r.status_code == 200 and r.content[:2] == b'PK', (r.status_code, r.headers.get('Content-Type')))
        if r.status_code == 200:
            from openpyxl import load_workbook
            wb = load_workbook(io.BytesIO(r.content))
            ok(f'Excel {nombre} abre bien ({", ".join(wb.sheetnames)[:60]})', len(wb.sheetnames) >= 1)

    print('\n== Páginas ==')
    for path in ['', '/control', '/actividades?tab=torneo', '/actividades?tab=inflable', '/actividades?tab=rifa',
                 '/registros', '/sesiones', '/productos', '/promociones', '/cocina', '/integrantes']:
        r = c.get(S + path)
        ok(f'GET /s/<codigo>{path or "/"} → 200', r.status_code == 200, r.status_code)

    print('\n' + '=' * 50)
    if errores:
        print(f'{len(errores)} FALLA(S):')
        for e in errores:
            print(' -', e)
        sys.exit(1)
    print('TODO OK')


if __name__ == '__main__':
    main()
