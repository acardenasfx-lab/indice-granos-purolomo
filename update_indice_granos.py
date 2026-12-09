#!/usr/bin/env python3
"""
Pipeline completo del Índice Compuesto de Granos v3.0:
  - Fundamental: USDA Official WASDE XML (ESMIS auto-discovery + histórico 2010->hoy)
  - Técnico: MA40 diario/semanal + RSI(14) + zona de reversión ±2σ (Yahoo Finance 1999->hoy)
  - Estacional: Retorno histórico y tasa de acierto estrictamente previos (2000->hoy)
  - Fondos (CFTC COT): Posicionamiento neto Managed Money + percentil 3 años (API oficial CFTC)
  - Estructura de Curva: Contratos futuros CBOT M1..M5 (Carry vs Backwardation)
  - Puente Compras: Perfil sugerido y velocidad diaria para AC · Cobertura Granos v2.6

100% Python estándar (sin dependencias pip externas) — ideal para GitHub Actions + Netlify.

Uso:
  python3 scripts/update_indice_granos.py
  python3 scripts/update_indice_granos.py --offline
"""
import argparse
import csv
import datetime
import io
import json
import math
import os
import re
import statistics
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data") if os.path.isdir(os.path.join(BASE_DIR, "data")) else BASE_DIR
XML_DIR = os.path.join(DATA_DIR, "wasde_xml") if os.path.isdir(os.path.join(DATA_DIR, "wasde_xml")) else BASE_DIR
DIST_DIR = os.path.join(BASE_DIR, "dist") if os.path.isdir(os.path.join(BASE_DIR, "dist")) else BASE_DIR
TEMPLATE_PATH = os.path.join(BASE_DIR, "template.html")
ART_OUT = "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/5d20689e-1a30-4e63-9065-abbd8b239969/indice_compuesto_granos.html"

PRODUCTS = {
    "maiz": {
        "nombre": "Maíz", "ticker": "ZC=F", "code": "ZC", "cftc": "002602",
        "unit": "¢/bu", "conv": 0.393679, "tpc": 127.006, "ac_sma": 40, "ac_min_atr": 0.00,
        "months": [(3, "H", "Mar"), (5, "K", "May"), (7, "N", "Jul"), (9, "U", "Sep"), (12, "Z", "Dic")],
    },
    "soya": {
        "nombre": "Soya", "ticker": "ZS=F", "code": "ZS", "cftc": "005602",
        "unit": "¢/bu", "conv": 0.367437, "tpc": 136.078, "ac_sma": 21, "ac_min_atr": 0.25,
        "months": [(1, "F", "Ene"), (3, "H", "Mar"), (5, "K", "May"), (7, "N", "Jul"), (8, "Q", "Ago"), (9, "U", "Sep"), (11, "X", "Nov")],
    },
    "harina": {
        "nombre": "Harina de soya", "ticker": "ZM=F", "code": "ZM", "cftc": "026603",
        "unit": "USD/st", "conv": 1.10231, "tpc": 90.7185, "ac_sma": 21, "ac_min_atr": 0.00,
        "months": [(1, "F", "Ene"), (3, "H", "Mar"), (5, "K", "May"), (7, "N", "Jul"), (8, "Q", "Ago"), (9, "U", "Sep"), (10, "V", "Oct"), (12, "Z", "Dic")],
    },
    "aceite": {
        "nombre": "Aceite de soya", "ticker": "ZL=F", "code": "ZL", "cftc": "007601",
        "unit": "¢/lb", "conv": 22.0462, "tpc": 27.2155, "ac_sma": 21, "ac_min_atr": 0.00,
        "months": [(1, "F", "Ene"), (3, "H", "Mar"), (5, "K", "May"), (7, "N", "Jul"), (8, "Q", "Ago"), (9, "U", "Sep"), (10, "V", "Oct"), (12, "Z", "Dic")],
    },
    "trigo": {
        "nombre": "Trigo", "ticker": "ZW=F", "code": "ZW", "cftc": "001602",
        "unit": "¢/bu", "conv": 0.367437, "tpc": 136.078, "ac_sma": 9, "ac_min_atr": 0.00,
        "months": [(3, "H", "Mar"), (5, "K", "May"), (7, "N", "Jul"), (9, "U", "Sep"), (12, "Z", "Dic")],
    },
}
PROD_ORDER = ["maiz", "soya", "harina", "aceite", "trigo"]


def curl_text(url, timeout=25):
    return subprocess.check_output(
        ["curl", "-sS", "-L", "--max-time", str(timeout), "-A", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36", url],
        text=True,
    )


def fetch_cbot_prices(offline=False):
    cache_path = os.path.join(DATA_DIR, "cbot_daily_2000.json")
    if offline and os.path.exists(cache_path):
        return json.load(open(cache_path))

    p1 = int(datetime.datetime(1999, 1, 1, tzinfo=datetime.timezone.utc).timestamp())
    p2 = int(datetime.datetime.now(datetime.timezone.utc).timestamp()) + 86400
    prices = {}
    for prod in PROD_ORDER:
        tk = PRODUCTS[prod]["ticker"]
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{tk}?period1={p1}&period2={p2}&interval=1d"
        j = json.loads(curl_text(url))["chart"]["result"][0]
        ts = j["timestamp"]
        cl = j["indicators"]["quote"][0]["close"]
        dedup = {}
        for t, c in zip(ts, cl):
            if c is None or c <= 0:
                continue
            d = datetime.datetime.fromtimestamp(t, tz=datetime.timezone.utc).strftime("%Y-%m-%d")
            dedup[d] = round(float(c), 4)
        prices[prod] = sorted(dedup.items())
    with open(cache_path, "w") as f:
        json.dump(prices, f)
    return prices


def fetch_cftc_cot(offline=False):
    """Fetch Disaggregated Futures-Only Managed Money positioning (2020->today) from official CFTC API."""
    cache_path = os.path.join(DATA_DIR, "cftc_cot_2020.json")
    if offline and os.path.exists(cache_path):
        return json.load(open(cache_path))

    cot = {}
    for prod in PROD_ORDER:
        code = PRODUCTS[prod]["cftc"]
        q = urllib.parse.urlencode({
            "$select": "report_date_as_yyyy_mm_dd,m_money_positions_long_all,m_money_positions_short_all,open_interest_all",
            "$where": f"cftc_contract_market_code='{code}' AND report_date_as_yyyy_mm_dd >= '2020-01-01'",
            "$order": "report_date_as_yyyy_mm_dd ASC",
            "$limit": 1000,
        })
        url = f"https://publicreporting.cftc.gov/resource/72hh-3qpy.json?{q}"
        try:
            raw_rows = json.loads(curl_text(url))
            parsed = []
            for r in raw_rows:
                dt = r["report_date_as_yyyy_mm_dd"][:10]
                lg = int(float(r["m_money_positions_long_all"]))
                sh = int(float(r["m_money_positions_short_all"]))
                oi = max(1, int(float(r["open_interest_all"])))
                net = lg - sh
                parsed.append({"fecha": dt, "long": lg, "short": sh, "net": net, "oi": oi, "net_pct_oi": round(net / oi * 100.0, 2)})
            # Deduplicate by date
            dedup = {r["fecha"]: r for r in parsed}
            series = [dedup[k] for k in sorted(dedup.keys())]
            # Compute rolling 3-year (156-week) percentile of Net Managed Money
            for i, row in enumerate(series):
                win = [x["net"] for x in series[max(0, i - 155) : i + 1]]
                rank = sum(1 for v in win if v <= row["net"])
                pct = round(rank / len(win) * 100.0, 1)
                row["pct_3y"] = pct
            cot[prod] = series
        except Exception as exc:
            print(f"  [aviso] Error CFTC para {prod}: {exc}")
            if os.path.exists(cache_path):
                cot[prod] = json.load(open(cache_path)).get(prod, [])
            else:
                cot[prod] = []
    with open(cache_path, "w") as f:
        json.dump(cot, f)
    return cot


def fetch_forward_curves(offline=False):
    """Fetch next 5 liquid CBOT delivery maturities from Yahoo Finance to compute Carry vs Backwardation."""
    cache_path = os.path.join(DATA_DIR, "cbot_curves.json")
    if offline and os.path.exists(cache_path):
        return json.load(open(cache_path))

    today = datetime.date.today()
    curves = {}
    for prod in PROD_ORDER:
        meta = PRODUCTS[prod]
        root = meta["code"]
        conv = meta["conv"]
        # Generate candidate maturities strictly after current delivery month (day > 5 -> skip current month)
        cands = []
        for yr in (today.year, today.year + 1, today.year + 2):
            for m_num, m_code, m_lbl in meta["months"]:
                # Skip contract if already in or past delivery month
                if (yr, m_num) <= (today.year, today.month):
                    continue
                yy = str(yr)[-2:]
                cands.append((f"{root}{m_code}{yy}.CBT", f"{m_lbl} '{yy}", f"{yr}-{m_num:02d}"))

        pts = []
        for sym, lbl, ym in cands[:8]:
            if len(pts) >= 5:
                break
            try:
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=5d&interval=1d"
                j = json.loads(curl_text(url, timeout=10))["chart"]["result"]
                if not j:
                    continue
                cl = [x for x in j[0]["indicators"]["quote"][0]["close"] if x is not None and x > 0]
                if not cl:
                    continue
                px = round(float(cl[-1]), 2 if prod != "harina" else 1)
                pts.append({"sym": sym.split(".")[0], "label": lbl, "ym": ym, "price": px, "usd_t": round(px * conv, 1)})
            except Exception:
                continue

        if len(pts) >= 3:
            m1 = pts[0]["price"]
            m2 = pts[1]["price"]
            m3 = pts[2]["price"]
            sp13_pts = round(m1 - m3, 2)
            sp13_pct = round((m1 - m3) / m1 * 100.0, 2)
            sp12_pct = round((m1 - m2) / m1 * 100.0, 2)
            sp13_usd_t = round((m1 - m3) * conv, 1)
            for p in pts:
                p["vs_m1_pct"] = round((p["price"] / m1 - 1.0) * 100.0, 2)
            if sp13_pct > 0.5 or sp12_pct > 0.35:
                regime = "Backwardation"
                note = "Curva invertida: estrechez física inmediata"
                rcls = "ig-neg"
            elif sp13_pct >= -1.2:
                regime = "Plana"
                note = "Curva plana / transición física"
                rcls = "ig-warn"
            else:
                regime = "Carry"
                note = "Contango normal: oferta física holgada"
                rcls = "ig-pos"
            curves[prod] = {
                "as_of": today.isoformat(),
                "contracts": pts,
                "m1_lbl": pts[0]["label"],
                "m3_lbl": pts[2]["label"],
                "spread_pts": sp13_pts,
                "spread_pct": sp13_pct,
                "spread_usd_t": sp13_usd_t,
                "regime": regime,
                "note": note,
                "cls": rcls,
            }
        else:
            curves[prod] = {"as_of": today.isoformat(), "contracts": pts, "spread_pts": 0, "spread_pct": 0, "spread_usd_t": 0, "regime": "Sin dato", "note": "", "cls": "ig-neu"}

    with open(cache_path, "w") as f:
        json.dump(curves, f, indent=2)
    return curves


def autodiscover_esmis_xmls(offline=False):
    """Automatically check USDA ESMIS publication page for any new official wasdeMMYY.xml releases."""
    if offline:
        return []
    os.makedirs(XML_DIR, exist_ok=True)
    discovered = []
    try:
        html = curl_text("https://esmis.nal.usda.gov/publication/world-agricultural-supply-and-demand-estimates", timeout=20)
        links = sorted(set(re.findall(r'/sites/default/release-files/\d+/wasde\d{4}\.xml', html)))
        # Keep only 2026+ releases (MMYY where YY >= 26)
        recent = []
        for lk in links:
            m = re.search(r'wasde(\d{2})(\d{2})\.xml$', lk)
            if not m:
                continue
            mm, yy = int(m.group(1)), int(m.group(2))
            if yy >= 26 and (yy > 26 or mm >= 11):
                recent.append((yy, mm, lk))
        for yy, mm, lk in sorted(recent):
            fn = os.path.basename(lk)
            dest = os.path.join(XML_DIR, fn)
            if not os.path.exists(dest):
                full_url = "https://esmis.nal.usda.gov" + lk
                print(f"  ↓ Descargando nuevo WASDE oficial desde USDA ESMIS: {fn}")
                subprocess.check_call(["curl", "-sS", "-L", "-A", "Mozilla/5.0", "-o", dest, full_url])
            discovered.append((dest, None))
    except Exception as exc:
        print(f"  [aviso] Auto-descubrimiento ESMIS omitido: {exc}")
    return discovered


def _fnum(s):
    return float(s.replace(",", "").strip())


def parse_wasde_xml(xml_path, pub_date_override=None):
    root = ET.parse(xml_path).getroot()
    rep11 = root.find(".//Report[@Name='sr11']")
    report_month = rep11.attrib.get("Report_Month", "").strip()
    page_title = rep11.attrib.get("page_title", "")
    wasde_num = None
    for tok in page_title.replace("-", " ").split():
        if tok.isdigit() and int(tok) >= 400:
            wasde_num = int(tok)
            break

    def parse_us_matrix(sr_name, mat_name):
        rep = root.find(f".//Report[@Name='{sr_name}']")
        mat = rep.find(mat_name)
        out = {}
        for el in mat.iter():
            if el.tag.startswith("attribute"):
                attr_name = list(el.attrib.values())[0].strip()
                vals = []
                for yg in el.iter():
                    if yg.tag.endswith("_year_group"):
                        yr = list(yg.attrib.values())[0].strip()
                        for mg in yg.iter():
                            if mg.tag.endswith("_month_group"):
                                mo = list(mg.attrib.values())[0].strip()
                                cell = mg.find(".//Cell")
                                if cell is not None and cell.attrib:
                                    v = list(cell.attrib.values())[0].strip()
                                    if any(ch.isdigit() for ch in v):
                                        vals.append((yr, mo, v))
                if vals:
                    out[attr_name.lower()] = vals
        return out

    def extract_us_su(d):
        end_k = next(k for k in d if "ending stock" in k)
        use_k = next(k for k in d if "use, total" in k)
        ev, uv = d[end_k], d[use_k]
        cur_yr_raw, _, cur_end_s = ev[-1]
        _, _, cur_use_s = uv[-1]
        campana = cur_yr_raw.split()[0]
        finales, uso = _fnum(cur_end_s), _fnum(cur_use_s)
        su = finales / uso * 100.0
        su_ant_misma = None
        if len(ev) >= 2 and ev[-2][0].split()[0] == campana:
            su_ant_misma = _fnum(ev[-2][2]) / _fnum(uv[-2][2]) * 100.0
        prev_e = [x for x in ev if x[0].split()[0] != campana]
        prev_u = [x for x in uv if x[0].split()[0] != campana]
        su_prev = _fnum(prev_e[-1][2]) / _fnum(prev_u[-1][2]) * 100.0 if prev_e else su
        return campana, finales, uso, su, su_prev, su_ant_misma

    def extract_world_su(sr_name, mat_name):
        rep = root.find(f".//Report[@Name='{sr_name}']")
        mat = rep.find(mat_name)
        for rg in mat.iter():
            if "World" in str(rg.attrib) and "Less" not in str(rg.attrib):
                mgs = [el for el in rg.iter() if el.tag.endswith("_month_group")]
                target = mgs[-1] if mgs else rg
                cells = [
                    list(c.attrib.values())[0]
                    for c in target.findall(".//Cell")
                    if c.attrib and any(ch.isdigit() for ch in list(c.attrib.values())[0])
                ]
                return _fnum(cells[-1]) / _fnum(cells[-3]) * 100.0
        return None

    w_trigo = extract_world_su("sr19", "matrix1")
    w_maiz = extract_world_su("sr23", "matrix1")
    w_soya = extract_world_su("sr28", "matrix3")

    us_map = {
        "trigo":  (parse_us_matrix("sr11", "matrix1"), w_trigo),
        "maiz":   (parse_us_matrix("sr12", "matrix2"), w_maiz),
        "soya":   (parse_us_matrix("sr15", "matrix1"), w_soya),
        "aceite": (parse_us_matrix("sr15", "matrix2"), w_soya),
        "harina": (parse_us_matrix("sr15", "matrix3"), w_soya),
    }

    pub_date = pub_date_override
    if not pub_date:
        dt = datetime.datetime.strptime(report_month, "%B %Y")
        pub_date = dt.strftime("%Y-%m-10")

    rows = []
    for prod in PROD_ORDER:
        d, su_mundo = us_map[prod]
        campana, finales, uso, su, su_prev, su_ant = extract_us_su(d)
        rows.append({
            "producto": prod, "fecha_pub": pub_date, "wasde": str(wasde_num),
            "reporte": report_month, "campana": campana,
            "finales": f"{finales:.1f}", "uso": f"{uso:.1f}",
            "su": f"{su:.2f}", "su_prev": f"{su_prev:.2f}",
            "su_ant_misma": f"{su_ant:.2f}" if su_ant is not None else "",
            "su_mundo": f"{su_mundo:.2f}",
        })
    return wasde_num, report_month, rows


def load_and_merge_balance(extra_xmls):
    rows = list(csv.DictReader(open(os.path.join(DATA_DIR, "seed_balance.csv"))))
    existing = {(r["producto"], r["wasde"]) for r in rows}

    os.makedirs(XML_DIR, exist_ok=True)
    xml_items = [(os.path.join(XML_DIR, fn), None) for fn in sorted(os.listdir(XML_DIR)) if fn.endswith(".xml")]
    xml_items.extend(extra_xmls)

    seen_paths = set()
    for xml_path, pub_d in xml_items:
        if xml_path in seen_paths:
            continue
        seen_paths.add(xml_path)
        w_num, rep_mo, new_rows = parse_wasde_xml(xml_path, pub_d)
        added = 0
        for r in new_rows:
            key = (r["producto"], r["wasde"])
            if key not in existing:
                rows.append(r)
                existing.add(key)
                added += 1
        if added:
            print(f"  + Incorporado WASDE {w_num} ({rep_mo}): {added} productos")

    rows.sort(key=lambda r: (r["producto"], r["fecha_pub"], int(r["wasde"])))
    return rows


def sma(vals, n):
    out = [None] * len(vals)
    s = 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n:
            s -= vals[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def rsi_wilder(vals, n=14):
    out = [None] * len(vals)
    ag = al = 0.0
    for i in range(1, len(vals)):
        d = vals[i] - vals[i - 1]
        g, l = max(d, 0.0), max(-d, 0.0)
        if i < n:
            ag += g; al += l
        elif i == n:
            ag = (ag + g) / n; al = (al + l) / n
            out[i] = 100.0 - 100.0 / (1.0 + (ag / al if al > 0 else 1e9))
        else:
            ag = (ag * (n - 1) + g) / n; al = (al * (n - 1) + l) / n
            out[i] = 100.0 - 100.0 / (1.0 + (ag / al if al > 0 else 1e9))
    return out


def to_weekly(bars):
    wk = {}
    for ds, c in bars:
        d = datetime.date.fromisoformat(ds)
        fri = (d + datetime.timedelta(days=(4 - d.weekday()) % 7)).isoformat()
        wk[fri] = c
    return sorted(wk.items())


def regimen_label(v):
    return "Alcista fuerte" if v >= 50 else "Alcista" if v >= 15 else "Neutral" if v > -15 else "Bajista" if v > -50 else "Bajista fuerte"


def compute_all_tables(prices, balance_rows, cot_data, curves):
    bal_by_p = {p: [r for r in balance_rows if r["producto"] == p] for p in PROD_ORDER}
    semanal_out, estac_out, indice_out, cot_out = [], [], [], []
    ac_bridge = {}

    for prod in PROD_ORDER:
        meta = PRODUCTS[prod]
        bars = prices[prod]
        dd, dc = [x[0] for x in bars], [x[1] for x in bars]
        dma40 = sma(dc, 40)
        drsi = rsi_wilder(dc, 14)
        dret = [None] + [dc[i] / dc[i - 1] - 1.0 for i in range(1, len(dc))]

        # AC v2.6 daily SMA
        sma_ac = sma(dc, meta["ac_sma"])
        last_c, last_sma_ac, prev_sma_ac = dc[-1], sma_ac[-1], sma_ac[-2]
        if last_c > last_sma_ac:
            ac_speed, ac_speed_lbl = 2.0, f"Rápido ×2.0 (sobre SMA{meta['ac_sma']})"
        elif last_c < last_sma_ac and last_sma_ac < prev_sma_ac:
            ac_speed, ac_speed_lbl = 0.75, f"Lento ×0.75 (bajo SMA{meta['ac_sma']}, pend. −)"
        else:
            ac_speed, ac_speed_lbl = 1.0, f"Normal ×1.0 (SMA{meta['ac_sma']})"

        # Weekly
        mw = to_weekly(bars)
        wd, wc = [x[0] for x in mw], [x[1] for x in mw]
        wma40, wrsi = sma(wc, 40), rsi_wilder(wc, 14)
        wret = [None] + [wc[i] / wc[i - 1] - 1.0 for i in range(1, len(wc))]
        for i in range(len(wd)):
            if wd[i] >= "2019-06-01":
                semanal_out.append({
                    "producto": prod, "fecha": wd[i],
                    "precio": f"{wc[i]:.2f}" if prod != "harina" else f"{wc[i]:.1f}",
                    "ma40": f"{wma40[i]:.3f}" if wma40[i] is not None else "",
                    "rsi": f"{wrsi[i]:.1f}" if wrsi[i] is not None else "",
                })

        # Monthly seasonality
        mo_close = {ds[:7]: (ds, c) for ds, c in bars}
        mos = sorted(mo_close.items())
        last_ym = dd[-1][:7]
        mrets = []
        for i in range(1, len(mos)):
            ym, (ds, c) = mos[i]
            _, (_, pc) = mos[i - 1]
            if ym == last_ym and int(ds[8:10]) < 28:
                continue
            mrets.append((int(ym[:4]), int(ym[5:7]), (c / pc - 1.0) * 100.0))

        for m_num in range(1, 13):
            vals = [x[2] for x in mrets if x[1] == m_num]
            estac_out.append({
                "producto": prod, "mes": str(m_num),
                "ret_prom": f"{statistics.mean(vals) if vals else 0.0:.2f}",
                "acierto": f"{round(sum(1 for v in vals if v > 0) / len(vals) * 100.0) if vals else 50}",
            })

        # COT CSV rows
        cot_series = cot_data.get(prod, [])
        for cr in cot_series:
            cot_out.append({
                "producto": prod, "fecha": cr["fecha"],
                "long": str(cr["long"]), "short": str(cr["short"]),
                "net": str(cr["net"]), "oi": str(cr["oi"]),
                "net_pct_oi": f"{cr['net_pct_oi']:.2f}", "pct_3y": f"{cr['pct_3y']:.1f}",
            })
        last_cot = cot_series[-1] if cot_series else {"fecha": "", "net": 0, "oi": 0, "net_pct_oi": 0.0, "pct_3y": 50.0}
        if last_cot["pct_3y"] <= 10.0:
            cot_flag, cot_cls = "Extremo Corto (Short-Squeeze)", "ig-warn"
        elif last_cot["pct_3y"] >= 90.0:
            cot_flag, cot_cls = "Extremo Largo (Saturado)", "ig-neg"
        else:
            cot_flag, cot_cls = "Normal", "ig-neu"

        # Monthly evaluation dates 2020->today
        eval_dates = []
        for ym, (ds, c) in mos:
            if ym >= "2020-01":
                y, m = int(ym[:4]), int(ym[5:7])
                if ym == last_ym:
                    eval_dates.append(dd[-1])
                else:
                    nxt = datetime.date(y + (m // 12), (m % 12) + 1, 1) - datetime.timedelta(days=1)
                    eval_dates.append(nxt.isoformat())
        if eval_dates[-1] != dd[-1]:
            eval_dates.append(dd[-1])

        b_rows = bal_by_p[prod]
        prod_ind = []
        for f_str in eval_dates:
            di = max(i for i in range(len(dd)) if dd[i] <= f_str)
            wi_c = [i for i in range(len(wd)) if wd[i] <= f_str]
            wi = len(wd) - 1 if f_str == dd[-1] else (wi_c[-1] if wi_c else len(wd) - 1)
            px = dc[di]

            b_idx = max(i for i, br in enumerate(b_rows) if br["fecha_pub"] <= f_str)
            br = b_rows[b_idx]
            su_val = float(br["finales"]) / float(br["uso"]) * 100.0
            su_prev = float(br["su_prev"])
            su_ant = float(br["su_ant_misma"]) if br["su_ant_misma"] else None
            su_mundo = float(br["su_mundo"])

            hist_su = [float(x["finales"]) / float(x["uso"]) * 100.0 for x in b_rows[: b_idx + 1]]
            hist_mu = [float(x["su_mundo"]) for x in b_rows[: b_idx + 1]]
            s_nivel = 100.0 * math.tanh((-(su_val - statistics.mean(hist_su)) / (statistics.stdev(hist_su) or 1e-9)) / 1.5)
            s_mundo = 100.0 * math.tanh((-(su_mundo - statistics.mean(hist_mu)) / (statistics.stdev(hist_mu) or 1e-9)) / 1.5)
            s_inter = 100.0 * math.tanh((-(su_val - su_prev) / su_prev) / 0.20) if su_prev > 0 else 0.0
            s_rev = 100.0 * math.tanh((-(su_val - su_ant) / su_ant) / 0.05) if (su_ant and su_ant > 0) else 0.0
            fundamental = 0.35 * s_nivel + 0.25 * s_inter + 0.25 * s_rev + 0.15 * s_mundo

            sw_raw = statistics.stdev(wret[wi - 39 : wi + 1])
            sd_raw = statistics.stdev(dret[di - 39 : di + 1])
            v40w, v40d = sw_raw * math.sqrt(40.0), sd_raw * math.sqrt(40.0)
            dist_w = (wc[wi] / wma40[wi] - 1.0) * 100.0
            pend_w = (wma40[wi] / wma40[wi - 4] - 1.0) * 100.0
            zext_w = (wc[wi] / wma40[wi] - 1.0) / (v40w or 1e-9)
            reversion = -1.0 if zext_w > 2.0 else (1.0 if zext_w < -2.0 else 0.0)

            zpd = (dc[di] / dma40[di] - 1.0) / (v40d or 1e-9)
            slp_w = (wma40[wi] / wma40[wi - 4] - 1.0) / (sw_raw or 1e-9)
            slp_d = (dma40[di] / dma40[di - 10] - 1.0) / (sd_raw or 1e-9)
            tw = 0.70 * (0.55 * math.tanh(zext_w) + 0.45 * math.tanh(slp_w / 2.0)) + 0.30 * math.tanh((wrsi[wi] - 50.0) / 25.0)
            td = 0.70 * (0.55 * math.tanh(zpd) + 0.45 * math.tanh(slp_d / 2.0)) + 0.30 * math.tanh((drsi[di] - 50.0) / 25.0)
            tecnico = 100.0 * (0.65 * tw + 0.35 * td)

            yr_now, mo_now = int(f_str[:4]), int(f_str[5:7])
            next_m = (mo_now % 12) + 1
            prior_m = [x for x in mrets if x[0] < yr_now]
            same_m = [x[2] for x in prior_m if x[1] == next_m]
            all_m = [x[2] for x in prior_m]
            avg_m = statistics.mean(same_m) if same_m else 0.0
            ac_m = sum(1 for v in same_m if v > 0) / len(same_m) * 100.0 if same_m else 50.0
            mu_all = statistics.mean(all_m) if all_m else 0.0
            sd_all = statistics.stdev(all_m) if len(all_m) > 1 else 5.0
            t_stat = (avg_m - mu_all) / (sd_all / math.sqrt(max(1, len(same_m))))
            estacional = 100.0 * (0.65 * math.tanh(t_stat / 1.5) + 0.35 * math.tanh((ac_m - 50.0) / 15.0))
            indice_val = 0.50 * fundamental + 0.35 * tecnico + 0.15 * estacional

            prod_ind.append({
                "producto": prod, "nombre": meta["nombre"], "fecha": f_str,
                "precio": f"{px:.2f}" if prod != "harina" else f"{px:.1f}",
                "indice": f"{indice_val:.1f}", "regimen": regimen_label(indice_val),
                "fundamental": f"{fundamental:.1f}", "tecnico": f"{tecnico:.1f}", "estacional": f"{estacional:.1f}",
                "s_nivel": f"{s_nivel:.1f}", "s_interanual": f"{s_inter:.1f}", "s_revision": f"{s_rev:.1f}", "s_mundo": f"{s_mundo:.1f}",
                "su": f"{su_val:.2f}", "su_prev_campana": f"{su_prev:.2f}", "su_mundo": f"{su_mundo:.2f}",
                "campana": br["campana"], "wasde": br["wasde"],
                "ma40_d": f"{dma40[di]:.3f}", "ma40_w": f"{wma40[wi]:.3f}",
                "dist_ma40_w": f"{dist_w:.2f}", "pend_ma40_w": f"{pend_w:.2f}",
                "rsi_d": f"{drsi[di]:.1f}", "rsi_w": f"{wrsi[wi]:.1f}",
                "zext_w": f"{zext_w:.2f}", "reversion": f"{reversion:.1f}",
                "estac_ret_prom": f"{avg_m:.2f}", "estac_acierto": f"{round(ac_m):.1f}",
                "ret_1m_fwd": "", "ret_3m_fwd": "",
            })

        for idx in range(len(prod_ind)):
            p_cur = float(prod_ind[idx]["precio"])
            if idx + 1 < len(prod_ind):
                prod_ind[idx]["ret_1m_fwd"] = f"{(float(prod_ind[idx + 1]['precio']) / p_cur - 1.0) * 100.0:.2f}"
            if idx + 3 < len(prod_ind):
                prod_ind[idx]["ret_3m_fwd"] = f"{(float(prod_ind[idx + 3]['precio']) / p_cur - 1.0) * 100.0:.2f}"

        indice_out.extend(prod_ind)

        # Integrated AC v2.6 profile recommendation (Índice + S/U + Curva + COT)
        ult = prod_ind[-1]
        idx_v, tec_v = float(ult["indice"]), float(ult["tecnico"])
        curv = curves.get(prod, {})
        is_backw = curv.get("regime") == "Backwardation"

        if idx_v >= 30 or (idx_v >= 15 and float(ult["s_nivel"]) >= 45) or (is_backw and idx_v >= 10):
            perfil_sug, perfil_cls = "Defensivo (Stop 75%)", "ig-neg"
            perfil_razon = "Curva en backwardation + sesgo alcista" if is_backw else "Índice/S-U alcista apretado"
        elif idx_v <= -15 and tec_v < 0 and not is_backw:
            perfil_sug, perfil_cls = "Participativo (Stop 35%)", "ig-pos"
            perfil_razon = "Tendencia bajista + curva sin estrés" + (" (ojo short-squeeze COT)" if last_cot["pct_3y"] <= 10 else "")
        else:
            perfil_sug, perfil_cls = "Balanceado (Stop 50%)", "ig-neu"
            perfil_razon = "Escenario mixto / equilibrio riesgo-costo"

        ac_bridge[prod] = {
            "code": meta["code"], "unit": meta["unit"], "conv": meta["conv"],
            "usd_t": round(last_c * meta["conv"], 1),
            "ac_sma": meta["ac_sma"], "ac_min_atr": meta["ac_min_atr"],
            "sma_ac_val": round(last_sma_ac, 2),
            "ac_speed": ac_speed, "ac_speed_lbl": ac_speed_lbl,
            "perfil_sug": perfil_sug, "perfil_cls": perfil_cls, "perfil_razon": perfil_razon,
            "cot_date": last_cot["fecha"], "cot_net": last_cot["net"],
            "cot_pct_oi": last_cot["net_pct_oi"], "cot_pct_3y": last_cot["pct_3y"],
            "cot_flag": cot_flag, "cot_cls": cot_cls,
            "curve": curv,
        }

    return indice_out, semanal_out, balance_rows, estac_out, cot_out, ac_bridge


def rows_to_csv(rows, fieldnames):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="Usar cachés locales sin llamadas de red")
    ap.add_argument("--wasde-xml", action="append", default=[], help="Ruta o URL de XML WASDE oficial adicional")
    ap.add_argument("--pub-date", default=None, help="Fecha YYYY-MM-DD para el XML pasado manualmente")
    args = ap.parse_args()

    extra_xmls = autodiscover_esmis_xmls(offline=args.offline)
    for item in args.wasde_xml:
        if item.startswith("http"):
            fn = os.path.basename(item.split("?")[0]) or "wasde_latest.xml"
            dest = os.path.join(XML_DIR, fn)
            os.makedirs(XML_DIR, exist_ok=True)
            subprocess.check_call(["curl", "-sS", "-L", "-A", "Mozilla/5.0", "-o", dest, item])
            extra_xmls.append((dest, args.pub_date))
        else:
            extra_xmls.append((item, args.pub_date))

    print("1) Precios CBOT (1999 -> hoy)...")
    prices = fetch_cbot_prices(offline=args.offline)
    last_date = prices["maiz"][-1][0]
    print(f"   Último cierre CBOT: {last_date}")

    print("2) Balances WASDE (2010 -> último oficial)...")
    balance_rows = load_and_merge_balance(extra_xmls)
    last_wasde = max(int(r["wasde"]) for r in balance_rows)
    last_wasde_rep = [r["reporte"] for r in balance_rows if int(r["wasde"]) == last_wasde][0]
    print(f"   Total registros WASDE: {len(balance_rows)} · Último: WASDE {last_wasde} ({last_wasde_rep})")

    print("3) Posicionamiento CFTC COT (Managed Money 2020 -> hoy)...")
    cot_data = fetch_cftc_cot(offline=args.offline)
    last_cot_date = cot_data["maiz"][-1]["fecha"] if cot_data.get("maiz") else ""
    print(f"   Último reporte CFTC COT: {last_cot_date}")

    print("4) Estructura de Curva CBOT (M1..M5 Carry vs Backwardation)...")
    curves = fetch_forward_curves(offline=args.offline)

    print("5) Calculando Índice Compuesto + COT + Curva + Puente AC v2.6...")
    indice_rows, semanal_rows, bal_rows, estac_rows, cot_rows, ac_bridge = compute_all_tables(prices, balance_rows, cot_data, curves)

    csv_bundle = {
        "indice": rows_to_csv(indice_rows, list(indice_rows[0].keys())),
        "semanal": rows_to_csv(semanal_rows, list(semanal_rows[0].keys())),
        "balance": rows_to_csv(bal_rows, list(bal_rows[0].keys())),
        "estac": rows_to_csv(estac_rows, list(estac_rows[0].keys())),
        "cot": rows_to_csv(cot_rows, list(cot_rows[0].keys())) if cot_rows else "producto,fecha,long,short,net,oi,net_pct_oi,pct_3y\n",
    }

    meta_info = {
        "last_date": last_date,
        "last_wasde": last_wasde,
        "last_wasde_report": last_wasde_rep,
        "last_cot_date": last_cot_date,
        "generated_at": datetime.date.today().strftime("%d/%m/%Y"),
        "ac_bridge": ac_bridge,
    }

    for k, txt in csv_bundle.items():
        with open(os.path.join(DATA_DIR, f"latest_{k}.csv"), "w") as f:
            f.write(txt)

    print(f"\n=== PANORAMA INTEGRADO ({last_date} · WASDE {last_wasde} · COT {last_cot_date}) ===")
    for p in PROD_ORDER:
        r = [x for x in indice_rows if x["producto"] == p][-1]
        b = ac_bridge[p]
        cv = b["curve"]
        print(f"  {r['nombre']:15s} | Idx={float(r['indice']):+5.1f} | COT={b['cot_net']:+8,d} (P{b['cot_pct_3y']:4.0f} {b['cot_flag'][:13]:13s}) | "
              f"Curva={cv.get('regime','—'):13s} ({cv.get('spread_pct',0):+5.2f}%) | AC: {b['perfil_sug']}")

    if os.path.exists(TEMPLATE_PATH):
        os.makedirs(DIST_DIR, exist_ok=True)
        tpl = open(TEMPLATE_PATH).read()
        html = tpl.replace("__INJECT_CSV_JSON__", json.dumps(csv_bundle, ensure_ascii=False))
        html = html.replace("__INJECT_META_JSON__", json.dumps(meta_info, ensure_ascii=False))
        out_dist = os.path.join(DIST_DIR, "index.html")
        with open(out_dist, "w") as f:
            f.write(html)
        if os.path.isdir(os.path.dirname(ART_OUT)):
            with open(ART_OUT, "w") as f:
                f.write(html)
        print(f"\nGenerado para Netlify: {out_dist} ({len(html):,} bytes)")
        print(f"Actualizado artefacto: {ART_OUT}")


if __name__ == "__main__":
    main()
