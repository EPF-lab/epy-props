"""On/Off por minutos en cancha y USG% de la temporada 2026-27, desde el jugada a jugada de ESPN (gratis, sin clave).

Reconstruye los quintetos de cada equipo en cada momento del partido (titulares del boxscore + cambios del jugada a
jugada; al empezar cada cuarto deduce quién estaba en cancha) y suma, por quinteto, los segundos jugados, lo que hizo
cada jugador y los totales del equipo. Con eso la pestaña On/Off filtra por compañeros EN o FUERA de la cancha (por
minutos, no por partidos) y calcula el USG%:
    USG% = 100 * (FGA + 0.44*FTA + TOV del jugador) / (FGA + 0.44*FTA + TOV del equipo mientras él está en cancha)

Del mismo jugada a jugada salen también:
  web/rotaciones.json  quién estuvo en cancha y cuándo, partido a partido (pestaña On/Off > Rotaciones)
      {v, asof, g:{eventId:[AAAAMMDD, local, visitante]}, n:{espnId:nombre}, r:{eventId:{EQUIPO:{espnId:[[entra, sale] en segundos]}}}}
  web/asistidas.json   canastas asistidas: % que concede cada defensa y % de cada jugador
      {v, asof, g:[[eventId, AAAAMMDD, equipo, rival, canastas, asistidas]], p:[[eventId, espnId, equipo, canastas, asistidas]]}

Escribe web/onoff.json. Es incremental: solo baja los partidos que faltan. Lo corre diario.py cada madrugada; a mano:
    python3 scripts/onoff.py            (añade lo que falte)
    python3 scripts/onoff.py --validar  (compara minutos y puntos con los boxscores de unos partidos)

Formato: {v, asof, temporada, g:{eventId: AAAAMMDD}, n:{espnId: nombre}, e:{espnId: equipo},
          t:{EQUIPO: [[segundos, [5 espnIds], [FGA, FTA, TOV, PTS, REB del equipo], [[11 números por jugador] x5]], ...]}}
Los 11 números de cada jugador (mismo orden que el quinteto): PTS REB AST 3PM 3PA FGM FGA FTM FTA TOV STL.
"""
import json
import os
import re
import sys
import time
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(RAIZ, "web", "onoff.json")
INICIO = os.environ.get("TEMPORADA_INICIO", "2026-10-20")
API = "https://site.web.api.espn.com/apis/site/v2/sports/basketball/nba/"
E2H = {"PHX": "PHO", "BKN": "BRK", "CHA": "CHO", "NO": "NOP", "SA": "SAS", "GS": "GSW", "NY": "NYK", "UTAH": "UTA", "WSH": "WAS"}
PTS, REB, AST, TPM, TPA, FGM, FGA, FTM, FTA, TOV, STL = range(11)
SUB = re.compile(r"^(.+?) enters the game for (.+)$")


def get(path, **q):
    url = API + path + ("?" + "&".join(f"{k}={v}" for k, v in q.items()) if q else "")
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as r:
                return json.load(r)
        except Exception:
            if i == 2:
                raise
            time.sleep(2 + 3 * i)


def reloj(p):
    """Segundos transcurridos en el partido al momento de la jugada."""
    per = (p.get("period") or {}).get("number", 1)
    txt = str((p.get("clock") or {}).get("displayValue", "0:00"))
    if ":" in txt:
        m, s = txt.split(":")
        resta = int(m) * 60 + float(s)
    else:
        resta = float(txt or 0)
    largo = 720 if per <= 4 else 300
    inicio = (per - 1) * 720 if per <= 4 else 4 * 720 + (per - 5) * 300
    return per, inicio + largo - resta, inicio, inicio + largo


def ids(p):
    return [str(x["athlete"]["id"]) for x in (p.get("participants") or []) if x.get("athlete", {}).get("id")]


def partido(eid):
    """Quintetos de un partido: {equipo: {quinteto: [segundos, tot[5], {id: stats[11]}]}}, nombres, equipo de cada id y
    el boxscore (minutos y puntos por jugador) para validar."""
    sm = get("summary", event=eid)
    comp = sm["header"]["competitions"][0]
    ab = {c["team"]["id"]: E2H.get(c["team"]["abbreviation"], c["team"]["abbreviation"]) for c in comp["competitors"]}
    equipo, nombres, titulares, box = {}, {}, defaultdict(set), {}
    for t in sm.get("boxscore", {}).get("players", []):
        eq = ab.get(t["team"]["id"])
        for blk in t.get("statistics", []):
            ix = {n: i for i, n in enumerate(blk.get("names") or [])}
            for a in blk.get("athletes", []):
                aid = str(a["athlete"]["id"])
                equipo[aid], nombres[aid] = eq, a["athlete"].get("displayName", aid)
                st = a.get("stats") or []
                if a.get("starter"):
                    titulares[eq].add(aid)
                if st and "MIN" in ix and str(st[ix["MIN"]]).isdigit():
                    box[aid] = (int(st[ix["MIN"]]), int(st[ix["PTS"]]) if str(st[ix["PTS"]]).isdigit() else 0)
    eqs = list(titulares)
    if len(eqs) != 2 or any(len(titulares[e]) != 5 for e in eqs):
        raise ValueError("sin titulares completos")
    plays = sm.get("plays") or []
    por_periodo = defaultdict(list)
    for p in plays:
        por_periodo[(p.get("period") or {}).get("number", 1)].append(p)

    def inicio_periodo(eq, pls, previo):
        """Quién empezó el cuarto: aparece antes de entrar (o sale sin haber entrado). Se completa con el quinteto
        que terminó el cuarto anterior si no aparece nadie más."""
        primero = {}
        for p in pls:
            m = SUB.match(p.get("text") or "")
            pi = ids(p)
            if m and len(pi) >= 2 and equipo.get(pi[0]) == eq:
                primero.setdefault(pi[0], "entra")
                primero.setdefault(pi[1], "juega")
                continue
            for a in pi:
                if equipo.get(a) == eq:
                    primero.setdefault(a, "juega")
        ini = [a for a, v in primero.items() if v == "juega"]
        for a in previo:
            if len(ini) >= 5:
                break
            if a not in primero and a not in ini:
                ini.append(a)
        return set(ini[:5])

    agg = {e: defaultdict(lambda: [0.0, [0] * 5, {}]) for e in eqs}
    en_cancha = {e: set(titulares[e]) for e in eqs}
    rot = {e: defaultdict(list) for e in eqs}          # espnId -> [[entra, sale]]
    desde = {}                                         # espnId -> segundo en que entró
    cans = {e: [0, 0] for e in eqs}                    # canastas de campo, asistidas
    cans_j = defaultdict(lambda: [0, 0])

    def entra(a, t):
        desde.setdefault(a, t)

    def sale(e, a, t):
        if a in desde:
            t0 = desde.pop(a)
            iv = rot[e][a]
            if iv and abs(iv[-1][1] - t0) < 1:
                iv[-1][1] = round(t)                   # sigue en cancha entre cuartos: un solo tramo
            elif t > t0:
                iv.append([round(t0), round(t)])

    def fila(eq):
        k = tuple(sorted(en_cancha[eq]))
        r = agg[eq][k]
        for a in k:
            r[2].setdefault(a, [0] * 11)
        return r

    def sumar(eq, aid, campo, v=1):
        r = fila(eq)
        if aid not in r[2]:
            r[2][aid] = [0] * 11            # jugador que no figura en el quinteto (dato incompleto): no se pierde
        r[2][aid][campo] += v

    for per in sorted(por_periodo):
        pls = por_periodo[per]
        if per > 1:
            for e in eqs:
                en_cancha[e] = inicio_periodo(e, pls, en_cancha[e])
        _, _, t0, t1 = reloj(pls[0])
        ultimo = t0
        for e in eqs:
            for a in en_cancha[e]:
                entra(a, t0)
        for p in pls:
            _, t, _, _ = reloj(p)
            t = min(max(t, ultimo), t1)
            if t > ultimo:
                for e in eqs:
                    if len(en_cancha[e]) == 5:
                        fila(e)[0] += t - ultimo
                ultimo = t
            txt, pi = p.get("text") or "", ids(p)
            eq = ab.get((p.get("team") or {}).get("id"))
            if (p.get("type") or {}).get("text") == "Substitution" or SUB.match(txt):
                if len(pi) >= 2 and equipo.get(pi[0]) in en_cancha:
                    e = equipo[pi[0]]
                    if pi[1] in en_cancha[e]:
                        sale(e, pi[1], t)
                    en_cancha[e].discard(pi[1])
                    en_cancha[e].add(pi[0])
                    entra(pi[0], t)
                continue
            if not pi or eq not in en_cancha:
                continue
            a = pi[0]
            if equipo.get(a) != eq:
                continue
            tl = txt.lower()
            if p.get("shootingPlay"):
                pa, metio = p.get("pointsAttempted"), bool(p.get("scoringPlay"))
                if pa == 1:
                    sumar(eq, a, FTA)
                    if metio:
                        sumar(eq, a, FTM); sumar(eq, a, PTS)
                elif pa in (2, 3):
                    sumar(eq, a, FGA)
                    if pa == 3:
                        sumar(eq, a, TPA)
                    if metio:
                        asis = len(pi) > 1 and "assist" in tl and equipo.get(pi[1]) == eq
                        cans[eq][0] += 1; cans_j[a][0] += 1
                        if asis:
                            cans[eq][1] += 1; cans_j[a][1] += 1
                        sumar(eq, a, FGM); sumar(eq, a, PTS, pa)
                        if pa == 3:
                            sumar(eq, a, TPM)
                        if len(pi) > 1 and "assist" in tl and equipo.get(pi[1]) == eq:
                            sumar(eq, pi[1], AST)
            elif "rebound" in tl:
                sumar(eq, a, REB)
            elif "turnover" in tl or "traveling" in tl:
                sumar(eq, a, TOV)
                if len(pi) > 1 and "steal" in tl:
                    o = equipo.get(pi[1])
                    if o in en_cancha and o != eq:
                        sumar(o, pi[1], STL)
        for e in eqs:                                   # resto del cuarto sin jugadas
            if len(en_cancha[e]) == 5 and t1 > ultimo:
                fila(e)[0] += t1 - ultimo
            for a in list(en_cancha[e]):
                sale(e, a, t1)
    for e in eqs:                                       # totales del equipo por quinteto
        for r in agg[e].values():
            tot = [0] * 5
            for s in r[2].values():
                tot[0] += s[FGA]; tot[1] += s[FTA]; tot[2] += s[TOV]; tot[3] += s[PTS]; tot[4] += s[REB]
            r[1] = tot
    extra = {"rot": {e: {a: v for a, v in rot[e].items() if v} for e in eqs}, "cans": cans,
             "cans_j": {a: v for a, v in cans_j.items()}, "home": next(ab[c["team"]["id"]] for c in comp["competitors"] if c["homeAway"] == "home"),
             "away": next(ab[c["team"]["id"]] for c in comp["competitors"] if c["homeAway"] == "away")}
    return agg, nombres, equipo, box, extra


def validar(n=6):
    """Compara los minutos y puntos reconstruidos con el boxscore en los últimos partidos del archivo."""
    d = json.load(open(OUT, encoding="utf-8"))
    errores = []
    for eid in sorted(d["g"], key=lambda k: d["g"][k])[-n:]:
        agg, nombres, _, box, _ = partido(eid)
        seg, pts = defaultdict(float), defaultdict(int)
        for e in agg:
            for k, r in agg[e].items():
                for a in k:
                    seg[a] += r[0]
                for a, s in r[2].items():
                    pts[a] += s[PTS]
        for a, (mn, pt) in box.items():
            if mn == 0 and seg[a] == 0:
                continue
            errores.append((abs(seg[a] / 60 - mn), abs(pts[a] - pt), nombres.get(a)))
    dm = sorted(x[0] for x in errores)
    print(f"Jugadores: {len(errores)} · minutos: mediana de error {dm[len(dm)//2]:.1f}, "
          f"{sum(x <= 2 for x in dm)}/{len(dm)} con 2 min o menos · puntos exactos {sum(x[1] == 0 for x in errores)}/{len(errores)}")
    peores = sorted(errores, reverse=True)[:5]
    print("Peores:", [(n_, round(m, 1), p) for m, p, n_ in peores])


ROT = os.path.join(RAIZ, "web", "rotaciones.json")
ASI = os.path.join(RAIZ, "web", "asistidas.json")


def _abrir(ruta, vacio):
    try:
        return json.load(open(ruta, encoding="utf-8"))
    except (OSError, ValueError):
        return vacio


def actualizar(hasta=None, pausa=0.2, limite=None):
    d = _abrir(OUT, {"v": 1, "temporada": "2026-27", "g": {}, "n": {}, "e": {}, "t": {}})
    R = _abrir(ROT, {"v": 1, "temporada": "2026-27", "g": {}, "n": {}, "r": {}})
    A = _abrir(ASI, {"v": 1, "temporada": "2026-27", "g": [], "p": []})
    ya_a = {str(r[0]) for r in A["g"]}
    hasta = hasta or (datetime.now(timezone(timedelta(hours=-4))).date() - timedelta(days=1))  # hasta ayer, hora de Caracas
    idx = {eq: {tuple(r[1]): r for r in filas} for eq, filas in d["t"].items()}   # quintetos ya guardados
    dia, nuevos = date.fromisoformat(INICIO), 0
    while dia <= hasta and (limite is None or nuevos < limite):
        for ev in get("scoreboard", dates=dia.strftime("%Y%m%d")).get("events", []):
            eid = str(ev["id"])
            falta = (eid not in d["g"], eid not in R["g"], eid not in ya_a)
            if not any(falta) or ev["status"]["type"]["name"] != "STATUS_FINAL" or (ev.get("season") or {}).get("type", 2) != 2:
                continue
            try:
                agg, nombres, equipo, _, x = partido(eid)
            except Exception as ex:
                print("  no se pudo leer", eid, ex)
                continue
            f = int(dia.strftime("%Y%m%d"))
            if falta[0]:
                for eq, lineups in agg.items():
                    tabla = idx.setdefault(eq, {})
                    for k, (seg, tot, st) in lineups.items():
                        if seg <= 0 and not any(any(v) for v in st.values()):
                            continue
                        r = tabla.get(k)
                        if r is None:
                            r = tabla[k] = [0, list(k), [0] * 5, [[0] * 11 for _ in k]]
                        r[0] = round(r[0] + seg)
                        r[2] = [a + b for a, b in zip(r[2], tot)]
                        for i, a in enumerate(k):
                            r[3][i] = [p + q for p, q in zip(r[3][i], st.get(a, [0] * 11))]
                for a, nm in nombres.items():
                    d["n"][a] = nm
                    d["e"][a] = equipo[a]           # equipo actual (el último partido)
                d["g"][eid] = f
            if falta[1]:
                R["g"][eid] = [f, x["home"], x["away"]]
                R["r"][eid] = x["rot"]
                for a, nm in nombres.items():
                    R["n"][a] = nm
            if falta[2]:
                for eq, (c, ca) in x["cans"].items():
                    op = x["away"] if eq == x["home"] else x["home"]
                    A["g"].append([int(eid), f, eq, op, c, ca])
                for a, (c, ca) in x["cans_j"].items():
                    A["p"].append([int(eid), a, equipo.get(a), c, ca])
                ya_a.add(eid)
            nuevos += 1
            time.sleep(pausa)
            if limite is not None and nuevos >= limite:
                break
        dia += timedelta(days=1)
    d["t"] = {eq: sorted(t.values(), key=lambda r: -r[0]) for eq, t in idx.items()}
    for X in (d, R, A):
        X["asof"] = hasta.isoformat()
    json.dump(d, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump(R, open(ROT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump(A, open(ASI, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    return nuevos, len(d["g"]), sum(len(v) for v in d["t"].values())


if __name__ == "__main__":
    if "--validar" in sys.argv:
        validar()
    else:
        n, g, q = actualizar()
        print(f"On/Off: {n} partidos nuevos; {g} partidos y {q} quintetos en {OUT}")
    sys.exit(0)
