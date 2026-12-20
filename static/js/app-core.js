/* Ventas Club — utilidades comunes a todas las pantallas.
   1) Cada formulario POST lleva un token unico: si se envia dos veces (doble
      toque o reintento tras un corte de internet) el servidor lo guarda una vez.
   2) Bloquea el boton mientras se envia un formulario normal.
   3) Achica las fotos en el celular antes de subirlas (rapido con datos moviles).
   4) Compartir archivos (Excel) directo por WhatsApp/correo desde el celular. */
(function () {
  'use strict';

  function nuevoToken() {
    try { if (crypto.randomUUID) return crypto.randomUUID(); } catch (e) {}
    return 't' + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
  }

  function ponerToken(form, renovar) {
    if (!form || (form.method || '').toLowerCase() !== 'post') return;
    let inp = form.querySelector('input[name="_token"]');
    if (!inp) {
      inp = document.createElement('input');
      inp.type = 'hidden';
      inp.name = '_token';
      form.appendChild(inp);
    }
    if (renovar || !inp.value) inp.value = nuevoToken();
  }
  window.VC = window.VC || {};
  window.VC.renovarToken = function (form) { ponerToken(form, true); };

  function prepararForms(raiz) {
    (raiz || document).querySelectorAll('form').forEach(f => ponerToken(f, false));
  }
  document.addEventListener('DOMContentLoaded', () => prepararForms());
  // Formularios agregados despues (listas que se recargan)
  new MutationObserver(muts => muts.forEach(m => m.addedNodes.forEach(n => {
    if (n.nodeType !== 1) return;
    if (n.tagName === 'FORM') ponerToken(n, false); else if (n.querySelectorAll) prepararForms(n);
  }))).observe(document.documentElement, { childList: true, subtree: true });

  // Bloqueo del doble envio en formularios normales (no AJAX)
  document.addEventListener('submit', ev => {
    const form = ev.target;
    if (ev.defaultPrevented || (form.method || '').toLowerCase() !== 'post') return;
    ponerToken(form, false);
    if (form.dataset.enviando === '1') { ev.preventDefault(); return; }
    form.dataset.enviando = '1';
    const btns = form.querySelectorAll('button[type="submit"], button:not([type]), input[type="submit"]');
    setTimeout(() => btns.forEach(b => {
      b.disabled = true;
      if (b === ev.submitter && !b.dataset.sinSpinner) {
        b.dataset.textoOriginal = b.innerHTML;
        b.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span> Guardando...';
      }
    }), 0);
    // Si algo falla y la pagina no cambia, se vuelve a habilitar
    setTimeout(() => {
      form.dataset.enviando = '';
      btns.forEach(b => { b.disabled = false; if (b.dataset.textoOriginal) b.innerHTML = b.dataset.textoOriginal; });
    }, 15000);
  });
  // Al volver con el boton "atras" la pagina puede venir de cache con botones bloqueados
  window.addEventListener('pageshow', e => {
    if (e.persisted) document.querySelectorAll('form').forEach(f => {
      f.dataset.enviando = '';
      f.querySelectorAll('button').forEach(b => { b.disabled = false; if (b.dataset.textoOriginal) b.innerHTML = b.dataset.textoOriginal; });
    });
  });

  // ---------- Fotos: se achican en el celular antes de subir ----------
  const MAX_LADO = 1400;
  async function achicarFoto(file) {
    if (!file || !file.type || !file.type.startsWith('image/') || file.type === 'image/gif') return file;
    if (file.size < 350 * 1024) return file;
    let bitmap = null;
    try {
      if (window.createImageBitmap) {
        try { bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' }); }
        catch (e) { bitmap = await createImageBitmap(file); }
      }
    } catch (e) { bitmap = null; }
    let w, h, fuente;
    if (bitmap) { w = bitmap.width; h = bitmap.height; fuente = bitmap; }
    else {
      fuente = await new Promise((ok, mal) => {
        const img = new Image();
        img.onload = () => ok(img); img.onerror = mal;
        img.src = URL.createObjectURL(file);
      });
      w = fuente.naturalWidth; h = fuente.naturalHeight;
    }
    const escala = Math.min(1, MAX_LADO / Math.max(w, h));
    const cw = Math.round(w * escala), ch = Math.round(h * escala);
    const canvas = document.createElement('canvas');
    canvas.width = cw; canvas.height = ch;
    canvas.getContext('2d').drawImage(fuente, 0, 0, cw, ch);
    const blob = await new Promise(ok => canvas.toBlob(ok, 'image/jpeg', 0.85));
    if (!blob || blob.size >= file.size) return file;
    const nombre = (file.name || 'foto').replace(/\.[^.]+$/, '') + '.jpg';
    return new File([blob], nombre, { type: 'image/jpeg', lastModified: Date.now() });
  }
  window.VC.achicarFoto = achicarFoto;

  document.addEventListener('change', async ev => {
    const inp = ev.target;
    if (!(inp instanceof HTMLInputElement) || inp.type !== 'file' || !inp.files || !inp.files.length) return;
    if (inp.dataset.procesado === '1') { inp.dataset.procesado = ''; return; }
    const f = inp.files[0];
    if (!f.type.startsWith('image/')) return;
    const form = inp.form;
    const btn = form && form.querySelector('button[type="submit"]');
    if (btn) btn.disabled = true;
    try {
      const chica = await achicarFoto(f);
      if (chica !== f && window.DataTransfer) {
        const dt = new DataTransfer(); dt.items.add(chica);
        inp.dataset.procesado = '1';
        inp.files = dt.files;
      }
    } catch (e) { /* si falla, se sube la original y el servidor la procesa */ }
    finally { if (btn) btn.disabled = false; }
  }, true);

  // ---------- Compartir un archivo (Excel) desde el celular ----------
  document.addEventListener('click', async ev => {
    const a = ev.target.closest('[data-compartir]');
    if (!a) return;
    ev.preventDefault();
    const url = a.getAttribute('href') || a.dataset.compartir;
    const original = a.innerHTML;
    a.innerHTML = '<span class="spinner-border spinner-border-sm" aria-hidden="true"></span> Preparando...';
    try {
      const r = await fetch(url, { credentials: 'same-origin' });
      if (!r.ok) throw new Error('No se pudo generar el archivo');
      const blob = await r.blob();
      let nombre = a.dataset.nombre || 'archivo.xlsx';
      const cd = r.headers.get('Content-Disposition') || '';
      const m = cd.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i);
      if (m) nombre = decodeURIComponent(m[1]);
      const archivo = new File([blob], nombre, { type: blob.type || 'application/octet-stream' });
      if (navigator.canShare && navigator.canShare({ files: [archivo] })) {
        try { await navigator.share({ files: [archivo], title: nombre }); }
        catch (e) { if (e.name !== 'AbortError') throw e; }
      } else {
        const tmp = document.createElement('a');
        tmp.href = URL.createObjectURL(blob); tmp.download = nombre;
        document.body.appendChild(tmp); tmp.click(); tmp.remove();
        setTimeout(() => URL.revokeObjectURL(tmp.href), 5000);
      }
    } catch (e) {
      alert((e && e.message) || 'No se pudo compartir. Intenta con "Descargar".');
    } finally { a.innerHTML = original; }
  });
})();

/* Montos escritos a la chilena en campos numericos: "2.500" -> 2500
   (si no, el celular podia interpretarlo como 2,5). */
document.addEventListener('change', ev => {
  const inp = ev.target;
  if (!(inp instanceof HTMLInputElement)) return;
  const esMonto = inp.type === 'number' || inp.inputMode === 'numeric';
  if (!esMonto) return;
  const v = (inp.value || '').trim();
  if (/^\$?\s*\d{1,3}([.,]\d{3})+$/.test(v) || /^\$\s*\d+$/.test(v)) {
    inp.value = v.replace(/[^\d]/g, '');
  }
}, true);
