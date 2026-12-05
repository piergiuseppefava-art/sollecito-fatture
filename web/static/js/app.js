// Comportamenti comuni dell'interfaccia. Tutto per delega sul documento: funziona anche
// dopo che htmx sostituisce parti della pagina. Nessun testo dal server diventa HTML qui:
// i messaggi si scrivono con textContent.
(function () {
  "use strict";

  const root = document.documentElement;
  const $ = (sel, el) => (el || document).querySelector(sel);

  // ------------------------------------------------------------ messaggi a comparsa
  const ICONS = {
    ok: '<svg class="ic" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/></svg>',
    err: '<svg class="ic" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="12" x2="12" y1="8" y2="12"/><line x1="12" x2="12.01" y1="16" y2="16"/></svg>',
    close: '<svg class="ic" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>',
  };

  function toast(text, kind) {
    const box = $("#toasts");
    if (!box || !text) return;
    const ok = kind !== "err";
    const el = document.createElement("div");
    el.className = "toast " + (ok ? "toast-ok" : "toast-err");
    el.setAttribute("role", ok ? "status" : "alert");
    el.innerHTML = ICONS[ok ? "ok" : "err"] + "<p></p>" +
      '<button type="button" aria-label="Chiudi">' + ICONS.close + "</button>";
    el.querySelector("p").textContent = text;
    const close = () => {
      el.classList.add("is-leaving");
      setTimeout(() => el.remove(), 200);
    };
    el.querySelector("button").addEventListener("click", close);
    box.appendChild(el);
    setTimeout(close, ok ? 4500 : 8000);
  }
  window.sollecitoToast = toast;

  document.body.addEventListener("toast", (e) => toast(e.detail.text, e.detail.kind));

  function showFlash() {
    const f = $("#flash");
    if (f) {
      toast(f.dataset.text, f.dataset.kind);
      f.remove();
    }
  }

  // errori del server sulle richieste htmx: un messaggio invece del silenzio
  document.body.addEventListener("htmx:responseError", (e) => {
    const status = e.detail.xhr.status;
    let text = "Qualcosa non ha funzionato. Riprova.";
    if (status === 403) text = "Sessione scaduta o richiesta non valida: ricarica la pagina.";
    try {
      const data = JSON.parse(e.detail.xhr.responseText);
      if (data && typeof data.detail === "string") text = data.detail;
    } catch (_) { /* risposta non JSON */ }
    toast(text, "err");
  });
  // pannello in caricamento e richiesta fallita: si chiude invece di restare vuoto
  document.body.addEventListener("htmx:responseError", (e) => {
    const t = e.detail.target;
    if (t && t.id === "drawer" && t.querySelector(".skeleton")) closeDrawer();
  });
  document.body.addEventListener("htmx:sendError", () =>
    toast("Server non raggiungibile. Controlla che sia acceso.", "err"));

  // ------------------------------------------------------------ menu e popover
  function closeMenus(except) {
    document.querySelectorAll("[data-menu][aria-expanded='true']").forEach((btn) => {
      if (btn === except) return;
      btn.setAttribute("aria-expanded", "false");
      const pop = document.getElementById(btn.dataset.menu);
      if (pop) pop.hidden = true;
    });
  }

  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-menu]");
    if (btn) {
      const pop = document.getElementById(btn.dataset.menu);
      const open = btn.getAttribute("aria-expanded") === "true";
      closeMenus(btn);
      btn.setAttribute("aria-expanded", open ? "false" : "true");
      if (pop) pop.hidden = open;
      return;
    }
    if (!e.target.closest(".popover")) closeMenus();
    if (!e.target.closest(".tb-search")) closeSearch();
  });

  // ------------------------------------------------------------ barra laterale
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-collapse]")) {
      const collapsed = root.classList.toggle("sb-collapsed");
      try {
        localStorage.setItem("sollecito.sidebar", collapsed ? "collapsed" : "open");
      } catch (_) { /* nessuna memoria */ }
    }
    if (e.target.closest("[data-sidebar-open]")) root.classList.add("sb-open");
    if (e.target.closest("[data-sidebar-close]") || e.target.closest(".sb-item")) {
      root.classList.remove("sb-open");
    }
  });

  // ------------------------------------------------------------ ricerca
  function closeSearch() {
    const pop = $("#search-results");
    if (pop) pop.innerHTML = "";
    const box = $(".tb-search");
    if (box) box.classList.remove("is-open");
  }

  document.addEventListener("focusin", (e) => {
    if (e.target.matches(".tb-search input")) e.target.closest(".tb-search").classList.add("is-open");
  });

  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      const input = $(".tb-search input");
      if (input) {
        e.preventDefault();
        input.focus();
        input.select();
      }
    }
    if (e.key === "Escape") {
      closeMenus();
      closeSearch();
      closeDrawer();
      root.classList.remove("sb-open");
      if (document.activeElement && document.activeElement.matches(".tb-search input")) {
        document.activeElement.blur();
      }
    }
    // frecce tra i risultati della ricerca
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && e.target.closest(".tb-search")) {
      const hits = Array.from(document.querySelectorAll("#search-results .hit"));
      if (!hits.length) return;
      e.preventDefault();
      const i = hits.indexOf(document.activeElement);
      const next = e.key === "ArrowDown" ? Math.min(i + 1, hits.length - 1) : Math.max(i - 1, -1);
      if (next < 0) $(".tb-search input").focus();
      else hits[next].focus();
    }
  });

  // ------------------------------------------------------------ pannello laterale
  function openDrawer() {
    root.classList.add("drawer-open");
    const d = $("#drawer");
    if (d) {
      d.removeAttribute("aria-hidden");
      setTimeout(() => {
        const focusable = d.querySelector("h2, button, a");
        if (focusable) focusable.focus({ preventScroll: true });
      }, 60);
    }
  }

  function closeDrawer() {
    if (!root.classList.contains("drawer-open")) return;
    root.classList.remove("drawer-open");
    const d = $("#drawer");
    if (d) d.setAttribute("aria-hidden", "true");
  }

  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-drawer-close]")) closeDrawer();
  });
  // il server chiude il pannello dopo un'azione riuscita (HX-Trigger: drawer-close)
  document.body.addEventListener("drawer-close", closeDrawer);

  document.body.addEventListener("htmx:beforeRequest", (e) => {
    if (e.detail.target && e.detail.target.id === "drawer") {
      e.detail.target.innerHTML = $("#drawer-loading").innerHTML;
      openDrawer();
    }
  });

  // ------------------------------------------------------------ finestra di conferma
  // Ogni elemento con hx-confirm passa da qui invece che dal confirm() del browser.
  document.body.addEventListener("htmx:confirm", (e) => {
    const question = e.detail.question;
    if (!question) return;
    e.preventDefault();
    const elt = e.detail.elt;
    const dlg = $("#confirm");
    dlg.classList.toggle("is-danger", elt.hasAttribute("data-danger"));
    $("#confirm-title").textContent = elt.dataset.confirmTitle || "Confermi?";
    $("#confirm-text").textContent = question;
    const ok = $("#confirm-ok");
    ok.textContent = elt.dataset.confirmOk || "Conferma";
    ok.className = "btn " + (elt.hasAttribute("data-danger") ? "btn-danger-solid" : "btn-primary");
    const onClose = () => {
      dlg.removeEventListener("close", onClose);
      if (dlg.returnValue === "ok") e.detail.issueRequest(true);
    };
    dlg.returnValue = "";
    dlg.addEventListener("close", onClose);
    dlg.showModal();
  });

  // ------------------------------------------------------------ suggerimento dei grafici
  // Ogni colonna, mese o riga di un grafico porta i suoi dati in data-tt-*: si mostrano qui
  // con textContent al passaggio del mouse o con il fuoco della tastiera.
  function showTip(el, x, y) {
    const tip = $("#chart-tip");
    if (!tip) return;
    tip.querySelector("b").textContent = el.dataset.ttValue || "";
    tip.querySelector("span").textContent = el.dataset.ttTitle || "";
    tip.querySelector("small").textContent = el.dataset.ttNote || "";
    tip.hidden = false;
    const w = tip.offsetWidth, h = tip.offsetHeight;
    let left = x + 14, top = y - h - 12;
    if (left + w > window.innerWidth - 8) left = x - w - 14;
    if (top < 8) top = y + 16;
    tip.style.left = left + "px";
    tip.style.top = top + "px";
  }
  function hideTip() {
    const tip = $("#chart-tip");
    if (tip) tip.hidden = true;
  }
  document.addEventListener("pointermove", (e) => {
    const el = e.target.closest && e.target.closest("[data-tt-value]");
    if (el) showTip(el, e.clientX, e.clientY);
    else hideTip();
  });
  document.addEventListener("focusin", (e) => {
    const el = e.target.closest && e.target.closest("[data-tt-value]");
    if (!el) return;
    const r = el.getBoundingClientRect();
    showTip(el, r.left + r.width / 2, r.top);
  });
  document.addEventListener("focusout", hideTip);
  window.addEventListener("scroll", hideTip, { passive: true });

  // ------------------------------------------------------------ selezione nelle tabelle
  // Casella in intestazione (data-select-all) e barra delle azioni (#bulk-bar) con il numero.
  function syncSelection(table) {
    if (!table) return;
    const boxes = Array.from(table.querySelectorAll("tbody input[name=id]"));
    const checked = boxes.filter((b) => b.checked);
    boxes.forEach((b) => b.closest("tr").classList.toggle("is-selected", b.checked));
    const all = table.querySelector("[data-select-all]");
    if (all) {
      all.checked = boxes.length > 0 && checked.length === boxes.length;
      all.indeterminate = checked.length > 0 && checked.length < boxes.length;
    }
    const bar = table.querySelector("#bulk-bar");
    if (bar) {
      bar.hidden = checked.length === 0;
      const n = bar.querySelector("[data-selected-count]");
      if (n) n.textContent = String(checked.length);
    }
  }
  document.addEventListener("change", (e) => {
    const t = e.target;
    if (t.matches("[data-select-all]")) {
      const table = t.closest("form, .card");
      table.querySelectorAll("tbody input[name=id]").forEach((b) => { b.checked = t.checked; });
      syncSelection(table);
    } else if (t.matches("tbody input[name=id]")) {
      syncSelection(t.closest("form, .card"));
    }
    // nomi dei file scelti nel caricamento
    if (t.matches("input[type=file]")) {
      const label = t.closest("label");
      const out = label && label.querySelector("[data-file-names]");
      if (out) {
        const names = Array.from(t.files).map((f) => f.name);
        out.textContent = names.length > 3
          ? names.slice(0, 3).join(", ") + " e altri " + (names.length - 3)
          : names.join(", ");
      }
    }
  });
  document.addEventListener("click", (e) => {
    const none = e.target.closest("[data-select-none]");
    if (none) {
      const table = none.closest("form, .card");
      table.querySelectorAll("tbody input[name=id]").forEach((b) => { b.checked = false; });
      syncSelection(table);
    }
    // moduli a comparsa dentro una pagina (nota, contestazione)
    const toggle = e.target.closest("[data-toggle]");
    if (toggle) {
      const box = document.getElementById(toggle.dataset.toggle);
      if (box) {
        box.hidden = !box.hidden;
        const field = !box.hidden && box.querySelector("textarea, input:not([type=hidden])");
        if (field) field.focus();
      }
    }
    // finestre (dialog) aperte da un pulsante
    const opener = e.target.closest("[data-dialog-open]");
    if (opener) {
      const dlg = document.getElementById(opener.dataset.dialogOpen);
      if (dlg) dlg.showModal();
    }
    const closer = e.target.closest("[data-dialog-close]");
    if (closer) {
      const dlg = closer.closest("dialog");
      if (dlg) dlg.close();
    }
  });
  document.body.addEventListener("htmx:afterRequest", (e) => {
    const elt = e.detail.elt;
    if (e.detail.successful && elt && elt.matches && elt.matches("[data-dialog-close-on-success]")) {
      const dlg = elt.closest("dialog");
      if (dlg) dlg.close();
      elt.reset();
    }
  });

  // ------------------------------------------------------------ variabili nel testo
  // Un pulsante data-insert scrive la variabile ({importo}, {iban}...) dove si trova il
  // cursore, nell'oggetto o nel testo: il valore lo mette il codice, al salvataggio.
  let lastField = null;
  document.addEventListener("focusin", (e) => {
    if (e.target.closest && e.target.closest("[data-var-editor]") && e.target.matches("input, textarea")) {
      lastField = e.target;
    }
  });
  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-insert]");
    if (!btn) return;
    const editor = btn.closest("[data-var-editor]");
    let field = lastField && editor && editor.contains(lastField) ? lastField : null;
    if (!field && editor) field = editor.querySelector("textarea");
    if (!field) return;
    const text = btn.dataset.insert;
    const start = field.selectionStart ?? field.value.length;
    const end = field.selectionEnd ?? start;
    field.setRangeText(text, start, end, "end");
    field.focus();
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });

  // ------------------------------------------------------------ abbinamento a mano
  // Totale delle rate spuntate, in centesimi interi, solo come indicazione: i controlli
  // veri (residuo, totale non oltre il movimento) li fa il server.
  function cents(text) {
    let t = String(text || "").replace(/[€\s]/g, "");
    if (t.includes(",")) t = t.replace(/\./g, "").replace(",", ".");
    if (!/^\d+(\.\d{1,2})?$/.test(t)) return null;
    const [whole, dec = ""] = t.split(".");
    return parseInt(whole, 10) * 100 + parseInt((dec + "00").slice(0, 2), 10);
  }
  function euros(c) {
    const s = String(Math.abs(c) % 100).padStart(2, "0");
    const w = Math.floor(Math.abs(c) / 100).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ".");
    return (c < 0 ? "−" : "") + w + "," + s + " €";
  }
  function allocTotal(box) {
    let total = 0;
    let bad = false;
    let overResidual = false;
    box.querySelectorAll("tr[data-line]").forEach((row) => {
      const check = row.querySelector("input[name=rata]");
      const amount = row.querySelector("input[data-amount]");
      if (amount) amount.disabled = !check.checked;
      if (!check.checked) return;
      const c = cents(amount.value || amount.placeholder);
      const over = c !== null && c > parseInt(row.dataset.residual, 10);
      amount.classList.toggle("is-invalid", c === null || over);
      if (c === null) bad = true;
      else if (over) overResidual = true;
      else total += c;
    });
    const limit = parseInt(box.dataset.limit, 10);
    const out = box.querySelector("[data-alloc-total]");
    if (!out) return;
    const left = limit - total;
    if (overResidual) bad = true;
    out.textContent = overResidual ? "un importo supera il residuo della rata"
      : bad ? "importo non valido" : `Abbinati ${euros(total)} su ${euros(limit)}` +
      (left > 0 && total ? ` · restano ${euros(left)}` : "") + (left < 0 ? " · oltre il movimento" : "");
    out.classList.toggle("is-bad", bad || left < 0);
    const submit = box.querySelector("button[type=submit]");
    if (submit) submit.disabled = bad || left < 0 || total === 0;
  }
  document.addEventListener("input", (e) => {
    const box = e.target.closest && e.target.closest("[data-alloc]");
    if (box) allocTotal(box);
  });
  document.addEventListener("change", (e) => {
    const box = e.target.closest && e.target.closest("[data-alloc]");
    if (box) allocTotal(box);
  });

  // ------------------------------------------------------------ tabelle in schede (telefono)
  // celle vuote nascoste e valori lunghi su tutta la riga: lo decide il CSS sotto i 640 pixel
  function markCells() {
    document.querySelectorAll(".table-cards td:not([data-cell])").forEach((td) => {
      const text = td.textContent.replace(/\s+/g, " ").trim();
      td.dataset.cell = "1";
      if (text === "" || text === "–" || text === "-") td.classList.add("is-empty");
      else if (text.length > 24) td.classList.add("is-wide");
    });
  }

  // ------------------------------------------------------------ schede che scorrono di lato
  function scrollHint(el) {
    const left = el.scrollLeft > 2;
    const right = el.scrollLeft + el.clientWidth < el.scrollWidth - 2;
    const more = left && right ? "both" : left ? "left" : right ? "right" : "";
    if (more) el.dataset.more = more; else delete el.dataset.more;
  }
  function scrollHints() {
    document.querySelectorAll(".status-tabs, .tabs").forEach((el) => {
      scrollHint(el);
      if (!el.dataset.hint) {
        el.dataset.hint = "1";
        el.addEventListener("scroll", () => scrollHint(el), { passive: true });
      }
    });
  }
  window.addEventListener("resize", scrollHints);

  // ------------------------------------------------------------ dopo ogni cambio di pagina
  function settle() {
    showFlash();
    document.querySelectorAll("[data-alloc]").forEach(allocTotal);
    markCells();
    scrollHints();
  }
  document.addEventListener("DOMContentLoaded", settle);
  document.body.addEventListener("htmx:afterSettle", settle);
  document.body.addEventListener("htmx:afterSwap", (e) => {
    if (e.detail.target && e.detail.target.id === "drawer") openDrawer();
  });
  if (document.readyState !== "loading") settle();
})();
