"""
Prepara los datos del día para la página y mide al modelo solo.

1. Partidos de hoy y líneas de props de las casas grandes (The Odds API) -> web/diario.json (la página lo lee sola).
2. Registro de la prueba del modelo -> web/registro.json:
   - guarda cada pick del día que pasa el filtro de DvP (con línea, cuotas, probabilidad, EV y si pasa también el de EV);
   - califica los picks de días anteriores con los resultados reales (marcadores de ESPN).

Uso:
    py diario.py                 (necesita la variable de entorno ODDS_API_KEY; en GitHub es un "secret")
    py diario.py --demo          (sin clave: inventa partidos y líneas para probar la página; no toca el registro)
    py diario.py --solo-calificar (no pide cuotas: solo califica el registro)
    py diario.py --fecha 2026-10-20 (prepara ese día; útil la víspera, cuando las casas ya publicaron las líneas)

Gasto de créditos: la lista de partidos es gratis; por cada partido se piden solo los mercados de PICKS en los que
algún jugador pasó el filtro de DvP (1 crédito por mercado, región "us"). Los resultados de ESPN no gastan créditos.
"""
import argparse, json, os, random, sys, time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import modelo as M  # noqa: E402
import actualizar_parametros as P  # noqa: E402

ROOT = M.ROOT
OUT, REG = os.path.join(ROOT, "web", "diario.json"), os.path.join(ROOT, "web", "registro.json")
API = "https://api.the-odds-api.com/v4/sports/basketball_nba"
ESPN = "https://site.web.api.espn.com/apis/site/v2/sports/basketball/nba"  # 2-dic: site.api.espn.com da 403
ESPN_VIEJA = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
CARACAS = timezone(timedelta(hours=-4))
MARKET = {"pts": "player_points", "reb": "player_rebounds", "ast": "player_assists", "tpm": "player_threes", "stl": "player_steals"}
MKEY = {v: k for k, v in MARKET.items()}
INICIO = os.environ.get("TEMPORADA_INICIO", "2026-10-20")   # antes de esta fecha (pretemporada) no se piden cuotas ni se registran picks
ALIAS = {"la clippers": "Los Angeles Clippers"}
key = M.key

def team(name, S):
    n = ALIAS.get(name.lower(), name)
    if n in S["teams"]: return n
    raise SystemExit(f"Equipo desconocido en la API: {name} (añádelo a ALIAS)")

def get(path, apikey, **params):
    import requests
    r = requests.get(f"{API}{path}", params={"apiKey": apikey, **params}, timeout=40)
    if r.status_code != 200: raise SystemExit(f"Error de la API {r.status_code}: {r.text[:200]}")
    return r.json(), r.headers.get("x-requests-remaining")

def today_window(fecha=None):
    if fecha:                                                         # --fecha AAAA-MM-DD: preparar otro día (p. ej. mañana)
        start = datetime.fromisoformat(fecha).replace(tzinfo=CARACAS)
        return start, start + timedelta(days=1)
    now = datetime.now(CARACAS)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)   # el día del calendario en Caracas:
    return start, start + timedelta(days=1)                           # corre a las 3 am y trae los partidos de esa noche

# ---------- registro y calificación ----------
def load_reg():
    try: return json.load(open(REG, encoding="utf-8"))
    except (OSError, ValueError): return {"v": 1, "picks": []}

def lesiones(S):
    """Reporte de lesiones de ESPN: {equipo: [[jugador, estado (Out/Questionable/...), tipo]]} (gratis, sin clave)."""
    d = espn("injuries")
    out = {}
    for t in (d or {}).get("injuries", []):
        n = ALIAS.get(str(t.get("displayName", "")).lower(), t.get("displayName"))
        if n not in S["teams"]: continue
        for x in t.get("injuries", []):
            nm = (x.get("athlete") or {}).get("displayName")
            if nm: out.setdefault(n, []).append([nm, x.get("status") or "", ((x.get("details") or {}).get("type") or "")])
    return out

def registrar(reg, fecha, juegos, lineas, S, les=None):
    """Rehace los picks de hoy con el método de las tablas de defensas (scripts/defensas.py), igual que la pestaña PICKS."""
    import defensas as DF
    D = json.load(open(DF.OUT, encoding="utf-8"))
    reg["picks"] = [e for e in reg["picks"] if e["fecha"] != fecha]
    for x in DF.picks_del_dia(D, S, juegos, les, lineas):
        st = next((l[1] for l in (les or {}).get(x["eq"], []) if key(l[0]) == key(x["pl"])), None)
        e = {"id": f"{fecha}|{x['pl']}|{x['k']}|{x['side']}", "fecha": fecha, "v": 2, **x, "res": None, "act": None}
        if st: e["les"] = st
        reg["picks"].append(e)

def espn(path, **params):
    import requests
    for att in range(3):
        try:
            for base in (ESPN, ESPN_VIEJA):
                r = requests.get(f"{base}/{path}", params=params, timeout=30)
                if r.status_code == 200: return r.json()
        except requests.RequestException: pass
        time.sleep(3 * (att + 1))
    return None

def box_del_dia(fecha):
    """{normKey(jugador): {pts, reb, ast, tpm, stl}} de los partidos terminados de esa fecha y si todos terminaron."""
    sb = espn("scoreboard", dates=fecha.replace("-", ""))
    if not sb: return None, False
    out, todos = {}, True
    for ev in sb.get("events", []):
        st = ev.get("status", {}).get("type", {})
        if not st.get("completed"):
            if st.get("name") not in ("STATUS_POSTPONED", "STATUS_CANCELED"): todos = False
            continue
        sm = espn("summary", event=ev["id"])
        for t in (sm or {}).get("boxscore", {}).get("players", []):
            for blk in t.get("statistics", []):
                names = blk.get("names") or blk.get("labels") or []
                ix = {n: i for i, n in enumerate(names)}
                for a in blk.get("athletes", []):
                    s = a.get("stats") or []
                    if a.get("didNotPlay") or not s or "PTS" not in ix: continue
                    num = lambda c: int(str(s[ix[c]]).split("-")[0]) if c in ix and str(s[ix[c]]).split("-")[0].lstrip("-").isdigit() else None
                    ath = a.get("athlete") or {}
                    nm = ath.get("displayName") or ath.get("fullName") or ath.get("shortName")
                    if not nm: continue
                    b = {"pts": num("PTS"), "reb": num("REB"), "ast": num("AST"), "tpm": num("3PT"), "stl": num("STL")}
                    if None not in (b["pts"], b["reb"], b["ast"]):
                        b.update(pra=b["pts"] + b["reb"] + b["ast"], ra=b["reb"] + b["ast"], pa=b["pts"] + b["ast"], pr=b["pts"] + b["reb"])
                    out[key(nm)] = b
    return out, todos

HIST = os.path.join(ROOT, "web", "historial.json")

def actualizar_historial(S, hoy, desde=None, guardar_cada=10, pausa=0.0):
    """Agrega a web/historial.json los partidos de la temporada nueva (desde INICIO hasta ayer) con los boxscores de ESPN.
    Mismo formato que fetch_gamelogs.py: [gameId, AAAAMMDD, equipo, rival, local(1/0), min, pts, reb, ast, triples, robos],
    más los tiros al final (TIROS: canastas, tiros de campo, intentos de triple, libres anotados, libres intentados),
    con el ID de la NBA del jugador (el de la página). Solo pide los días que faltan (ESPN es gratis)."""
    try: H = json.load(open(HIST, encoding="utf-8"))
    except (OSError, ValueError): H = {"v": 1, "asof": None, "temporadas": [], "p": {}}
    hechos = set(H.get("espn_fechas", []))
    ids = {key(p[0]): str(p[10]) for p in S["players"] if p[10]}
    abbr = lambda n: (S["teams"].get(ALIAS.get(n.lower(), n)) or [None, None])[1]
    d, fin, nuevos, dias = date.fromisoformat(desde or INICIO), date.fromisoformat(hoy), 0, []
    def guardar():
        for lst in H["p"].values(): lst.sort(key=lambda r: r[1])
        H["espn_fechas"] = sorted(hechos); H["asof"] = max(H.get("asof") or "", (date.today()).isoformat())
        for f_ in hechos:
            y, m = int(f_[:4]), int(f_[5:7]); t = f"{y}-{str(y + 1)[2:]}" if m >= 10 else f"{y - 1}-{str(y)[2:]}"
            if t not in H.setdefault("temporadas", []): H["temporadas"].append(t)
        H["temporadas"].sort()
        json.dump(H, open(HIST, "w", encoding="utf-8"), separators=(",", ":"))
    while d < fin:
        f = d.isoformat(); d += timedelta(days=1)
        if f in hechos: continue
        sb = espn("scoreboard", dates=f.replace("-", ""))
        if not sb: continue
        evs = [e for e in sb.get("events", []) if (e.get("season") or {}).get("type", 2) == 2]   # solo temporada regular
        if any(not e.get("status", {}).get("type", {}).get("completed") for e in evs): continue   # día sin terminar: se reintenta mañana
        for ev in evs:
            comp = ev["competitions"][0]["competitors"]
            eq = {c["team"]["id"]: (abbr(c["team"]["displayName"]), c["homeAway"] == "home") for c in comp}
            sm = espn("summary", event=ev["id"])
            if pausa: time.sleep(pausa)
            for t in (sm or {}).get("boxscore", {}).get("players", []):
                tid = t.get("team", {}).get("id"); me, home = eq.get(tid, (None, False))
                op = next((v[0] for k, v in eq.items() if k != tid), None)
                if not me or not op: continue
                for blk in t.get("statistics", []):
                    ix = {n: i for i, n in enumerate(blk.get("names") or [])}
                    for a in blk.get("athletes", []):
                        st = a.get("stats") or []
                        pid = ids.get(key((a.get("athlete") or {}).get("displayName", "")))
                        if a.get("didNotPlay") or not st or not pid or "PTS" not in ix: continue
                        n = lambda c: int(str(st[ix[c]]).split("-")[0].split(":")[0]) if c in ix and str(st[ix[c]]).split("-")[0].split(":")[0].isdigit() else 0
                        row = [int(ev["id"]), int(f.replace("-", "")), me, op, 1 if home else 0, n("MIN"), n("PTS"), n("REB"), n("AST"), n("3PT"), n("STL")] + tiros(st, ix)
                        lst = H["p"].setdefault(pid, [])
                        if not any(r[0] == row[0] for r in lst): lst.append(row); nuevos += 1
        hechos.add(f); dias.append(f)
        if pausa: time.sleep(pausa)
        if len(dias) % guardar_cada == 0: guardar()          # guarda el avance por si se corta
    nt = completar_tiros(H, ids)                              # partidos viejos de esta temporada sin tiros (una sola vez)
    if dias or nt: guardar()
    return nuevos, dias

def tiros(st, ix):
    """[canastas, tiros de campo, intentos de triple, libres anotados, libres intentados] de una fila del boxscore de ESPN."""
    def ma(c):
        v = str(st[ix[c]]).split("-") if c in ix else []
        return [int(x) if x.isdigit() else 0 for x in v] if len(v) == 2 else [0, 0]
    fg, tp, ft = ma("FG"), ma("3PT"), ma("FT")
    return [fg[0], fg[1], tp[1], ft[0], ft[1]]

def completar_tiros(H, ids, limite=400):
    """Agrega los tiros (TIROS) a las filas de esta temporada que se guardaron antes de que existieran. Devuelve cuántas completó."""
    ini = int(INICIO.replace("-", "")); filas = defaultdict(list)
    for pid, lst in H["p"].items():
        for r in lst:
            if r[1] >= ini and len(r) == 11: filas[r[0]].append((pid, r))
    n = 0
    for gid in sorted(filas)[:limite]:
        sm = espn("summary", event=gid)
        if not sm: continue
        por = {pid: r for pid, r in filas[gid]}
        for t in sm.get("boxscore", {}).get("players", []):
            for blk in t.get("statistics", []):
                ix = {c: i for i, c in enumerate(blk.get("names") or [])}
                for a in blk.get("athletes", []):
                    r = por.get(ids.get(key((a.get("athlete") or {}).get("displayName", ""))))
                    if r is not None and len(r) == 11 and a.get("stats"): r += tiros(a["stats"], ix); n += 1
    return n

def calificar(reg, hoy):
    """Pone el resultado (W/L/P; NJ = no jugó, anulada; SL = sin línea) a los picks de días anteriores."""
    pend = defaultdict(list)
    for e in reg["picks"]:
        if e.get("res") is None and e["fecha"] < hoy: pend[e["fecha"]].append(e)
    n = 0
    for f, es in sorted(pend.items()):
        box, todos = box_del_dia(f)
        if box is None: continue
        viejo = (date.fromisoformat(hoy) - date.fromisoformat(f)).days >= 3
        for e in es:
            s = box.get(key(e["pl"]))
            if s and s.get(e["k"]) is not None:
                e["act"] = s[e["k"]]
                if e.get("ln") is None: e["res"] = "SL"
                elif e["act"] == e["ln"]: e["res"] = "P"
                else: e["res"] = "W" if (e["act"] > e["ln"]) == (e["side"] == "O") else "L"
                n += 1
            elif todos or viejo:
                e["res"] = "NJ"; n += 1
    return n

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--demo", action="store_true"); ap.add_argument("--solo-calificar", action="store_true")
    ap.add_argument("--fecha", help="AAAA-MM-DD: preparar ese día en vez de hoy (hora de Caracas)")
    a = ap.parse_args()
    S = M.load_snap(); start, end = today_window(a.fecha); hoy = start.date().isoformat()
    # El horario de GitHub llega con horas de retraso; el día lo lanza antes un disparador en el PC del usuario.
    # Si el horario llega después y el día ya está hecho, no repite (no gasta créditos de The Odds API otra vez).
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule" and not a.fecha and not a.demo and os.path.exists(OUT):
        prev = json.load(open(OUT, encoding="utf-8"))
        if prev.get("fecha") == hoy and prev.get("fuente") == "the-odds-api":
            print(f"{hoy} ya se preparó ({prev.get('generado')}): el horario no lo repite."); return
    if a.solo_calificar:
        reg = load_reg(); n = calificar(reg, hoy)
        json.dump(reg, open(REG, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        print(f"Calificados {n} picks."); return
    if not a.demo:
        try:
            nh, dh = actualizar_historial(S, hoy)
            print(f"Historial: {nh} partidos nuevos de jugador ({len(dh)} días) -> {HIST}")
            # promedios y DvP de la página mezclados con los partidos de esta temporada, antes de elegir mercados
            r = P.actualizar(S, json.load(open(HIST, encoding="utf-8"))); P.guardar(S)
            print(f"Parámetros: {r['jugadores']} jugadores con partidos de esta temporada; {len(r['traspasos'])} cambios de equipo")
            import defensas as DF                 # tablas de lo que concede cada equipo (pestaña PICKS), rehechas cada día
            DD = DF.construir(); json.dump(DD, open(DF.OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
            print(f"Defensas: tablas al {DD['asof']} -> {DF.OUT}")
        except Exception as ex:                   # el historial no debe tumbar el proceso diario
            print("Historial/parámetros: no se pudo actualizar:", ex)
        try:                                      # resultados de las proyecciones del análisis (web/proyecciones.json)
            import calificar_proyecciones as CP
            print(f"Proyecciones del análisis calificadas: {CP.calificar(hoy, box_del_dia)}")
        except Exception as ex:
            print("Proyecciones: no se pudieron calificar:", ex)
        try:                                      # mapa de tiros de la pestaña Partidos (web/tiros.json, ESPN)
            import tiros as T
            n, g, k = T.actualizar()
            print(f"Tiros: {n} partidos nuevos; {g} partidos y {k} tiros")
        except Exception as ex:
            print("Tiros: no se pudieron actualizar:", ex)
        try:                                      # On/Off por minutos en cancha y USG% (web/onoff.json, ESPN)
            import onoff as OF
            n, g, q = OF.actualizar()
            print(f"On/Off: {n} partidos nuevos; {g} partidos y {q} quintetos")
            if os.environ.get("GITHUB_ACTIONS"):  # el workflow solo hace git add de su lista; estos los deja preparados aquí
                import subprocess                 # (cambiar diario.yml pide un permiso "workflow" que este PC no tiene)
                subprocess.run(["git", "add", "web/onoff.json", "web/rotaciones.json", "web/asistidas.json"], cwd=ROOT, check=False)
        except Exception as ex:
            print("On/Off: no se pudo actualizar:", ex)
    md = M.Modelo(S)
    data = {"v": 1, "fecha": hoy, "generado": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "fuente": "demo" if a.demo else "the-odds-api", "juegos": [], "lineas": {}, "creditos": None, "nota": ""}
    if a.demo:
        rnd = random.Random(start.date().toordinal()); teams = list(S["teams"]); rnd.shuffle(teams)
        for i in range(5):
            h, w = teams[2 * i], teams[2 * i + 1]
            data["juegos"].append({"id": f"demo{i}", "local": h, "visitante": w,
                                   "hora": (start + timedelta(hours=13 + i % 3)).astimezone(timezone.utc).isoformat()})
            for x in md.candidatos(h, w):
                b = M.base(x["p"], x["k"])
                if b is None: continue
                ln = max(.5, round(b * rnd.uniform(.85, 1.1)) - .5)
                books = [{"b": bk, "ln": ln, "o": round(rnd.uniform(1.75, 2.05), 2), "u": round(rnd.uniform(1.75, 2.05), 2)} for bk in ("draftkings", "fanduel")]
                data["lineas"].setdefault(key(x["p"][0]), {})[x["k"]] = books
        data["nota"] = "Datos INVENTADOS para probar la página."
    else:
        apikey = os.environ.get("ODDS_API_KEY", "").strip()
        if not apikey: raise SystemExit("Falta ODDS_API_KEY")
        fmt = lambda d: d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        import defensas as DF
        DD = json.load(open(DF.OUT, encoding="utf-8"))
        events, left = get("/events", apikey, commenceTimeFrom=fmt(start), commenceTimeTo=fmt(end))
        for ev in events:
            h, w = team(ev["home_team"], S), team(ev["away_team"], S)
            data["juegos"].append({"id": ev["id"], "local": h, "visitante": w, "hora": ev["commence_time"]})
            # mercados de las jugadas de las tablas de defensas; solo puntos y asistencias para no gastar más créditos que antes
            need = sorted({MARKET[x["k"]] for x in DF.picks_del_dia(DD, S, [{"local": h, "visitante": w}]) if x["k"] in ("pts", "ast")})
            if not need or hoy < INICIO: continue
            odds, left = get(f"/events/{ev['id']}/odds", apikey, regions="us", markets=",".join(need), oddsFormat="decimal")
            for bk in odds.get("bookmakers", []):
                for m in bk.get("markets", []):
                    k = MKEY.get(m["key"])
                    if not k: continue
                    rows = {}
                    for o in m.get("outcomes", []):          # {"name":"Over","description":"Jugador","price":1.87,"point":24.5}
                        pl, side = o.get("description"), (o.get("name") or "").lower()
                        if not pl or o.get("point") is None or side not in ("over", "under"): continue
                        r = rows.setdefault((key(pl), o["point"]), {"b": bk["key"], "ln": o["point"], "o": None, "u": None})
                        r["o" if side == "over" else "u"] = o["price"]
                    for (pk, _), r in rows.items():
                        data["lineas"].setdefault(pk, {}).setdefault(k, []).append(r)
        data["creditos"] = int(left) if left and left.isdigit() else left
        data["lesiones"] = lesiones(S)
        if not events: data["nota"] = "Hoy no hay partidos de la NBA."
        elif hoy < INICIO: data["nota"] = f"Pretemporada: las cuotas se empiezan a pedir el {INICIO}."
    json.dump(data, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    n = sum(len(v) for v in data["lineas"].values())
    print(f"{hoy}: {len(data['juegos'])} partidos, {n} líneas de jugador/mercado, créditos restantes: {data['creditos']} -> {OUT}")
    if a.demo: return
    reg = load_reg(); nc = calificar(reg, hoy)
    if hoy >= INICIO: registrar(reg, hoy, data["juegos"], data["lineas"], S, data.get("lesiones"))
    json.dump(reg, open(REG, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    hoy_p = [e for e in reg["picks"] if e["fecha"] == hoy]
    print(f"Registro: {nc} picks calificados; hoy {len(hoy_p)} picks de las tablas de defensas -> {REG}")

if __name__ == "__main__": main()
