// Cursore visibile e niente bordi di selezione nella registrazione (registra.py).
(() => {
  const add = () => {
    if (document.getElementById('demo-cursor')) return;
    const c = document.createElement('div');
    c.id = 'demo-cursor';
    c.style.cssText = 'position:fixed;left:-50px;top:-50px;width:22px;height:22px;margin:-11px 0 0 -11px;'
      + 'border-radius:50%;background:rgba(255,255,255,.85);border:2px solid rgba(8,12,18,.9);'
      + 'box-shadow:0 2px 10px rgba(0,0,0,.5);z-index:2147483647;pointer-events:none;'
      + 'transition:transform .12s ease;';
    document.body.appendChild(c);
    const st = document.createElement('style');
    st.textContent = '*:focus, *:focus-visible { outline: none !important; }';
    document.head.appendChild(st);
    document.addEventListener('mousemove', e => { c.style.left = e.clientX + 'px'; c.style.top = e.clientY + 'px'; }, true);
    document.addEventListener('mousedown', () => { c.style.transform = 'scale(.7)'; }, true);
    document.addEventListener('mouseup', () => { c.style.transform = 'scale(1)'; }, true);
  };
  if (document.body) add(); else document.addEventListener('DOMContentLoaded', add);
})();
