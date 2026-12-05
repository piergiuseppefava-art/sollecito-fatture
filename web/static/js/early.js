// Prima del disegno della pagina: barra laterale compressa se l'utente l'aveva compressa.
try {
  if (localStorage.getItem("sollecito.sidebar") === "collapsed") {
    document.documentElement.classList.add("sb-collapsed");
  }
} catch (e) {
  /* memoria del browser non disponibile: barra aperta */
}
