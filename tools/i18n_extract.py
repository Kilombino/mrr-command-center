#!/usr/bin/env python3
"""The panel's translatable messages (1.7.0): every message id the browser may look up.

The Spanish text is the message id. Three sources:
- static HTML (www/index.html outside its scripts, and the sign-in page in dashboard.py):
  each text node and the title / placeholder / aria-label / alt attributes, whitespace
  collapsed, as www/i18n.js translates them;
- the scripts: the first argument of T('…') (a plain string literal, never with ${…});
- the server's messages in Spanish (errors, notes, the automatic rentals' log): string
  literals and f-strings of the Python modules, an f-string's {expression} becoming a
  {name} placeholder, as tsrv() in www/i18n.js matches them.

usage: python3 tools/i18n_extract.py            # prints the ids, one JSON list
       python3 tools/i18n_extract.py --missing  # ids missing from each www/i18n/<lang>.json
"""
import ast
import html.parser
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LANGS = ["en", "pt", "fr", "de", "it"]
ATTRS = ("title", "placeholder", "aria-label", "alt")
PY_MODULES = ["dashboard.py", "audit.py", "autorent.py", "alerts.py", "pyblock.py", "p2hash.py", "tickets.py",
              "mrr_bot.py", "gateways.py", "detect.py", "earnings.py", "webhooks.py"]
SPANISH = re.compile(r"[áéíóúñ¿¡ÁÉÍÓÚÑ]|\b(el|la|los|las|del|una|sin|ya|tu|tus|que|por|para|con|está|hay|aún|"
                     r"alquiler|alquileres|pedido|dirección|clave|falta|primero|ese|esa|este|esta|nada|cada)\b", re.I)


def norm(s):
    return re.sub(r"\s+", " ", s).strip()


def has_letters(s):
    return bool(re.search(r"[A-Za-zÀ-ÿ]", s))


class Static(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "textarea"):
            self.skip += 1
        for k, v in attrs:
            if k in ATTRS and v and has_letters(v) and "${" not in v:
                self.ids.append(norm(v))

    def handle_endtag(self, tag):
        if tag in ("script", "style", "textarea") and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip and has_letters(data):
            self.ids.append(norm(data))


def static_ids(text):
    p = Static()
    p.feed(text)
    return p.ids


JS_T = re.compile(r"""(?<![\w$.])T\(\s*('(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*"|`(?:[^`\\$]|\\.)*`)""")


def js_unescape(lit):
    body = lit[1:-1]
    return re.sub(r"\\(u[0-9a-fA-F]{4}|.)", lambda m: chr(int(m.group(1)[1:], 16)) if m.group(1)[0] == "u"
                  and len(m.group(1)) == 5 else {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), body)


def js_ids(text):
    return [js_unescape(m.group(1)) for m in JS_T.finditer(text)]


def scripts_of(html_text):
    return re.findall(r"<script>(.*?)</script>", html_text, re.S)


def without_scripts(html_text):
    return re.sub(r"<script\b[^>]*>.*?</script>", "", html_text, flags=re.S)


def _name(node, used):
    """A placeholder name for an f-string's expression."""
    n = None
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
        n = node.slice.value
    for sub in ([] if n else ast.walk(node)):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and re.fullmatch(r"[A-Za-z_]\w*", sub.value):
            n = sub.value
            break
        if isinstance(sub, ast.Attribute):
            n = sub.attr
            break
        if isinstance(sub, ast.Name):
            n = sub.id
            break
    n = re.sub(r"\W", "", n or "v") or "v"
    base, i = n, 2
    while n in used:
        n, i = f"{base}{i}", i + 1
    used.add(n)
    return n


def fstring_id(node):
    used, out = set(), []
    for v in node.values:
        if isinstance(v, ast.Constant):
            out.append(str(v.value))
        else:
            out.append("{" + _name(v.value, used) + "}")
    return "".join(out)


def python_ids(path):
    with open(path) as f:
        tree = ast.parse(f.read())
    doc = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            doc.add(id(node.value))              # docstrings and bare strings: no UI
    inner = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            for v in node.values:
                inner.add(id(v))
    out = []
    for node in ast.walk(tree):
        if id(node) in doc or id(node) in inner:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            s = node.value
        elif isinstance(node, ast.JoinedStr):
            s = fstring_id(node)
        else:
            continue
        if len(s) > 400 or "<html" in s or not SPANISH.search(s) or not has_letters(s):
            continue
        out.append(s.strip())
    return out


def login_html():
    with open(os.path.join(ROOT, "dashboard.py")) as f:
        tree = ast.parse(f.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "LOGIN_HTML" for t in node.targets):
            return node.value.value
    return ""


def all_ids():
    with open(os.path.join(ROOT, "www", "index.html")) as f:
        page = f.read()
    ids = static_ids(without_scripts(page)) + static_ids(login_html())
    for sc in scripts_of(page):
        ids += js_ids(sc)
    with open(os.path.join(ROOT, "www", "i18n.js")) as f:
        ids += js_ids(f.read())
    for m in PY_MODULES:
        ids += python_ids(os.path.join(ROOT, m))
    out, seen = [], set()
    for s in ids:
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def load(lang):
    path = os.path.join(ROOT, "www", "i18n", lang + ".json")
    if not os.path.isfile(path):
        return {}
    with open(path) as f:
        return json.load(f)


def main():
    ids = all_ids()
    if "--missing" in sys.argv:
        for lang in LANGS:
            d = load(lang)
            miss = [s for s in ids if not d.get(s)]
            print(f"{lang}: {len(miss)} missing of {len(ids)}")
            if "-v" in sys.argv:
                for s in miss:
                    print("   ", json.dumps(s, ensure_ascii=False))
        return
    print(json.dumps(ids, ensure_ascii=False, indent=0))


if __name__ == "__main__":
    main()
