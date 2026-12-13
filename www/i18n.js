// MRR Command Center — translations (1.7.0).
//
// The panel was written in Spanish, and the Spanish text stays the message id (gettext
// style): T("Guardar") is "Guardar" in Spanish and whatever /i18n/<lang>.json says in the
// other languages, English when a language lacks a message. Placeholders are {name}:
// a message 'quedan {h} h' is called with {h: 5}. Static HTML is translated once at start, text node by text node
// plus the title / placeholder / aria-label attributes (I18N.start). Messages the server
// sends in Spanish (errors and notes) go through tsrv(), which also matches the ones with
// values in them ("no se pudo leer tus alquileres de MRR: {err}").
//
// The language: the one chosen in the header (localStorage mrrcc.lang), else the first of
// the browser's languages we have, else English.
(function(){
  const LANGS = {en:'English', es:'Español', pt:'Português', fr:'Français', de:'Deutsch', it:'Italiano'};
  const KEY = 'mrrcc.lang';
  const SRC = 'es';
  let lang = 'en', dict = {}, fallback = {}, pats = null, bound = false;

  function stored(){ try{ return localStorage.getItem(KEY); }catch(e){ return null; } }
  function pick(){
    const s = stored(); if(s && LANGS[s]) return s;
    const prefs = (navigator.languages && navigator.languages.length) ? navigator.languages : [navigator.language || ''];
    for(const p of prefs){ const b = String(p||'').toLowerCase().split(/[-_]/)[0]; if(LANGS[b]) return b; }
    return 'en';
  }
  function fill(s, v){
    if(!v) return s;
    return s.replace(/\{(\w+)\}/g, (m, k) => Object.prototype.hasOwnProperty.call(v, k) ? String(v[k]) : m);
  }
  function lookup(s){
    if(lang === SRC) return s;
    if(!bound) bind();
    const r = dict[s];
    if(r != null && r !== '') return r;
    const f = fallback[s];
    return (f != null && f !== '') ? f : s;
  }
  function t(s, v){ return fill(lookup(String(s)), v); }

  // Server messages: exact ids first, then the ids with {placeholders} as patterns; the
  // values caught are themselves translated (an error inside an error).
  const ESC = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  function patterns(){
    if(pats) return pats;
    pats = [];
    const ids = new Set(lang === SRC ? [] : [...Object.keys(fallback), ...Object.keys(dict)]);
    for(const id of ids){
      if(id.indexOf('{') < 0) continue;
      const names = []; let rx = '';
      id.split(/(\{\w+\})/).forEach(part => {
        const m = /^\{(\w+)\}$/.exec(part);
        if(m){ names.push(m[1]); rx += '([\\s\\S]*?)'; } else rx += ESC(part);
      });
      if(!names.length || id.replace(/\{\w+\}/g, '').trim().length < 6) continue;   // too loose to match on
      pats.push({re: new RegExp('^' + rx + '$'), id, names});
    }
    pats.sort((a, b) => b.id.length - a.id.length);
    return pats;
  }
  function tsrv(s, depth){
    if(s == null || lang === SRC) return s;
    if(!bound) bind();
    s = String(s);
    if(!s.trim()) return s;
    const exact = dict[s] || fallback[s];
    if(exact) return exact;
    if((depth||0) > 2 || s.length > 600) return s;
    for(const p of patterns()){
      const m = p.re.exec(s); if(!m) continue;
      const v = {}; p.names.forEach((n, i) => { v[n] = tsrv(m[i+1], (depth||0)+1); });
      return t(p.id, v);
    }
    return s;
  }

  // Static HTML: each text node and the attributes people read, translated once.
  const ATTRS = ['title', 'placeholder', 'aria-label', 'alt'];
  function norm(s){ return s.replace(/\s+/g, ' ').trim(); }
  function dom(root){
    if(lang === SRC) return;
    root = root || document.body;
    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {acceptNode: n => {
      const p = n.parentNode && n.parentNode.nodeName;
      return (p === 'SCRIPT' || p === 'STYLE' || p === 'TEXTAREA') ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT; }});
    const nodes = []; while(w.nextNode()) nodes.push(w.currentNode);
    for(const n of nodes){
      const raw = n.nodeValue, k = norm(raw); if(!k || !/[A-Za-zÀ-ÿ]/.test(k)) continue;
      const tr = lookup(k); if(tr === k) continue;
      const lead = /^\s/.test(raw) ? ' ' : '', trail = /\s$/.test(raw) ? ' ' : '';
      n.nodeValue = lead + tr + trail;
    }
    root.querySelectorAll('[' + ATTRS.join('],[') + ']').forEach(el => {
      for(const a of ATTRS){ const v = el.getAttribute(a); if(!v) continue; const k = norm(v);
        if(!/[A-Za-zÀ-ÿ]/.test(k)) continue; const tr = lookup(k); if(tr !== k) el.setAttribute(a, tr); }
    });
    root.querySelectorAll('option').forEach(o => { const k = norm(o.textContent); const tr = lookup(k); if(tr !== k) o.textContent = tr; });
  }

  function set(l){ if(!LANGS[l]) return; try{ localStorage.setItem(KEY, l); }catch(e){} location.reload(); }

  function selector(el){
    if(!el) return;
    el.innerHTML = Object.entries(LANGS).map(([k, n]) => `<option value="${k}"${k === lang ? ' selected' : ''}>${n}</option>`).join('');
    el.value = lang;
    el.onchange = () => set(el.value);
  }

  // The dictionaries load as scripts written into the page while it is being parsed, so they
  // are there before the panel's own script runs: no flash of Spanish, no waiting.
  lang = pick();
  document.documentElement.lang = lang;
  window.I18N_DICT = window.I18N_DICT || {};
  if(lang !== SRC){
    const need = lang === 'en' ? ['en'] : [lang, 'en'];
    for(const l of need) document.write('<script src="/i18n/' + l + '.js"><\/script>');
  }
  function bind(){ bound = true; dict = (window.I18N_DICT[lang]) || {}; fallback = lang === 'en' ? {} : (window.I18N_DICT.en || {}); pats = null; }

  // Called first thing by the page's script (the dictionaries have loaded by then).
  function start(){ bind(); dom(document.body); selector(document.getElementById('lang-sel')); }

  window.I18N = {LANGS, start, dom, set, selector, get lang(){ return lang; }, source: SRC};
  window.T = t;
  window.tsrv = tsrv;
})();
