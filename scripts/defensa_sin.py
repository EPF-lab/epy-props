"""
Defensa de un equipo por posición según qué defensores jugaron (con / sin).

Usa las mismas filas que las tablas de defensas (web/defensas.json: real frente a esperado de cada rival)
y los minutos de cada defensor en web/historial.json. Sirve para cuando falta un defensor clave:
"¿cuánto empeora Boston contra pívots sin Queta?".

  py scripts/defensa_sin.py BOS C,PF --def "Neemias Queta" "Mitchell Robinson" --fuera "Neemias Queta"
  py scripts/defensa_sin.py BOS C --def "Neemias Queta" "Mitchell Robinson" --fuera "Neemias Queta" \
        --guardar --jugador "Danny Wolf" --nota "pts O8.5 -124"

--min      minutos para contar que un defensor "jugó" (por defecto 15)
--mercados por defecto pts,reb,ast,3pa,tpm,pra
--guardar  añade el caso a docs/evals/casos_defensa.csv (local, no se sube) para revisarlo cuando se repita
El factor "encogido" acerca las muestras cortas al total del equipo (6 rivales de previa): úsalo con menos de 6 rivales.
"""
import argparse, csv, datetime, json, os, sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import modelo as M

ROOT = M.ROOT
PREVIA = 6
REGISTRO = os.path.join(ROOT, "docs", "evals", "casos_defensa.csv")
CAMPOS = ["fecha", "equipo", "fuera", "pos", "mercado", "combinacion_hoy", "n_hoy", "f_hoy", "f_hoy_encogido",
          "n_total", "f_total", "otras", "jugador", "nota"]


def pid_de(S, nombre):
    k = M.key(nombre)
    for p in S["players"]:
        if M.key(p[0]) == k and p[10]:
            return p[10], p[0]
    raise SystemExit(f"No encuentro a {nombre} en la página (agrégalo con agregar_jugadores.py)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("equipo")
    ap.add_argument("posiciones")
    ap.add_argument("--def", dest="defensores", nargs="+", required=True)
    ap.add_argument("--fuera", nargs="*", default=[])
    ap.add_argument("--min", type=float, default=15)
    ap.add_argument("--mercados", default="pts,reb,ast,3pa,tpm,pra")
    ap.add_argument("--guardar", action="store_true")
    ap.add_argument("--jugador", default="")
    ap.add_argument("--nota", default="")
    a = ap.parse_args()

    eq = a.equipo.upper()
    S = M.load_snap()
    D = json.load(open(os.path.join(ROOT, "web", "defensas.json"), encoding="utf-8"))
    H = json.load(open(os.path.join(ROOT, "web", "historial.json"), encoding="utf-8"))["p"]
    desde = int(D.get("desde", 0))

    defs = []
    for n in a.defensores:
        pid, nombre = pid_de(S, n)
        mins = {r[1]: r[5] for r in H.get(pid, []) if r[1] >= desde and r[2] == eq}
        defs.append((nombre.split()[-1], nombre, mins))
    fuera = {M.key(n) for n in a.fuera}
    hoy = tuple(c for c, nombre, _ in defs if M.key(nombre) not in fuera)

    def combo(fecha):
        return tuple(c for c, _, mins in defs if (mins.get(fecha) or 0) >= a.min)

    def nombre_combo(c):
        if not c:
            return "ninguno"
        if len(c) == len(defs):
            return "todos" if len(defs) > 2 else " y ".join(c)
        return "solo " + " y ".join(c)

    print(f"{eq} · defensa por posición según quién jugó ({a.min:g}+ min) · datos al {D.get('asof')}")
    for c, nombre, mins in defs:
        jugados = [m for m in mins.values() if m]
        print(f"  {nombre}: {len(jugados)} partidos, {sum(jugados) / max(1, len(jugados)):.1f} min"
              + ("  ← FUERA HOY" if c not in hoy else ""))
    print(f"  Hoy: {nombre_combo(hoy)}")

    filas_csv = []
    for pos in a.posiciones.upper().split(","):
        for mk in a.mercados.split(","):
            filas = D["filas"].get(f"{eq}|{pos}|{mk}", [])
            if not filas:
                continue
            g = {}
            for f in filas:
                r = g.setdefault(combo(f[0]), [0.0, 0.0, 0, 0])
                r[0] += f[3]; r[1] += f[4]; r[2] += 1; r[3] += f[3] > f[4]
            tr, te = sum(v[0] for v in g.values()), sum(v[1] for v in g.values())
            ftot = tr / te if te else None
            if not ftot:
                continue
            esp_medio = te / len(filas)
            print(f"\n  {pos} {mk}: total x{ftot:.2f} ({len(filas)} rivales)")
            otras = []
            for c in sorted(g, key=lambda c: (-len(c), c)):
                r_, e_, n, sup = g[c]
                fc = r_ / e_ if e_ else 0
                fe = (r_ + PREVIA * ftot * esp_medio) / (e_ + PREVIA * esp_medio)
                marca = "  ← HOY" if c == hoy else ""
                corta = "  (muestra corta)" if n < PREVIA else ""
                print(f"    {nombre_combo(c):<28} {n:>3} rivales  x{fc:.2f}  encogido x{fe:.2f}  superaron {sup}/{n}{corta}{marca}")
                if c != hoy:
                    otras.append(f"{nombre_combo(c)} x{fc:.2f} ({n})")
            h = g.get(hoy)
            if not h:
                print(f"    {nombre_combo(hoy):<28}   0 rivales: sin datos; usa las otras combinaciones  ← HOY")
            filas_csv.append({
                "fecha": datetime.date.today().isoformat(), "equipo": eq, "fuera": "; ".join(a.fuera), "pos": pos,
                "mercado": mk, "combinacion_hoy": nombre_combo(hoy), "n_hoy": h[2] if h else 0,
                "f_hoy": round(h[0] / h[1], 3) if h and h[1] else "",
                "f_hoy_encogido": round((h[0] + PREVIA * ftot * esp_medio) / (h[1] + PREVIA * esp_medio), 3) if h else "",
                "n_total": len(filas), "f_total": round(ftot, 3), "otras": " | ".join(otras),
                "jugador": a.jugador, "nota": a.nota})

    if a.guardar and filas_csv:
        nuevo = not os.path.exists(REGISTRO)
        os.makedirs(os.path.dirname(REGISTRO), exist_ok=True)
        with open(REGISTRO, "a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=CAMPOS)
            if nuevo:
                w.writeheader()
            w.writerows(filas_csv)
        print(f"\nGuardado en {os.path.relpath(REGISTRO, ROOT)} ({len(filas_csv)} filas)")


if __name__ == "__main__":
    main()
