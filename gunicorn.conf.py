# Configuracion de gunicorn (Render lo carga automaticamente desde la raiz).
# 1 proceso con varios hilos: atiende varios celulares a la vez sin que una
# subida de foto o un Excel bloquee al resto, y sin duplicar memoria.
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"
workers = 1
worker_class = 'gthread'
threads = 8
timeout = 120          # subidas de fotos desde datos moviles pueden tardar
graceful_timeout = 30
keepalive = 5
accesslog = '-'
errorlog = '-'
loglevel = 'info'
