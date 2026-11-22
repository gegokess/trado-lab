"""H32: Long nach langem unterem Docht, Stop unter dem Docht, Ziel 1 R oder 2 R, gegen Kontrollen (LABORBUCH.md).

Aufruf:  python -m scan.h32_docht_long          In-Sample bis OOS_START
         python -m scan.h32_docht_long --oos    einmalig ab OOS_START (nur für Treffer-Zellen gedacht)
"""
import argparse
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.config import MAKER_FEE, OOS_START, RAW_DIR, RUNS_DIR, TAKER_FEE
from scan.h31_docht_4h import bracket

SWEEP_N = 20
N_KONTROLLE = 10
HALTEN_KERZEN = 6
ZIELE = (1.0, 2.0)
RAHMEN = {"1h": 3_600_000, "4h": 14_400_000}


def auswerten(symbol: str, rahmen: str, oos: bool, rng) -> tuple[list, list]:
    ms = RAHMEN[rahmen]
    m1 = pd.read_parquet(RAW_DIR / f"{symbol}_1m.parquet")
    grenze = pd.Timestamp(OOS_START, tz="UTC").value // 1_000_000
    ts = m1.ts_open.to_numpy()
    high, low, close = (m1[c].to_numpy() for c in ("high", "low", "close"))
    k = m1.assign(ts=m1.ts_open // ms * ms).groupby("ts").agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last")).reset_index()
    o, h, l, c = k.open, k.high, k.low, k.close
    tr = np.maximum(h - l, np.maximum((h - c.shift()).abs(), (l - c.shift()).abs()))
    atr = tr.rolling(14).mean().shift(1)
    docht = np.minimum(o, c) - l
    ev = (docht >= atr) & (docht > (c - o).abs())
    vor_l = l.shift(1).rolling(SWEEP_N).min()
    sweep = (l < vor_l) & (c > vor_l)
    stop_abst = c - (l - 0.1 * atr)
    start_ms = k.ts + ms
    im_teil = (start_ms >= grenze) if oos else (start_ms < grenze)
    gueltig = im_teil & atr.notna() & (start_ms + HALTEN_KERZEN * ms <= ts[-1])
    jahr = pd.to_datetime(k.ts, unit="ms").dt.year
    n_min = HALTEN_KERZEN * ms // 60_000
    pool = {y: np.flatnonzero((~ev & gueltig & (jahr == y)).to_numpy()) for y in jahr.unique()}

    zeilen, trades = [], []
    for ziel_r in ZIELE:
        for nur_sweep in (False, True):
            idx = np.flatnonzero((ev & gueltig & (sweep if nur_sweep else True)).to_numpy())
            rs, kr, frei_ab = [], [], -1
            for j in idx:
                i = int(np.searchsorted(ts, start_ms.iloc[j]))
                if i <= frei_ab or i >= len(ts):
                    continue
                e, ds = float(c.iloc[j]), float(stop_abst.iloc[j])
                r, getroffen, ende = bracket(high, low, close, i, 1, e, ziel_r * ds, n_min, ds)
                frei_ab = ende
                aus = e + ziel_r * ds if getroffen else (e - ds if r == -1.0 else close[ende])
                gebuehr = (TAKER_FEE * e + (MAKER_FEE if getroffen else TAKER_FEE) * aus) / ds
                rs.append((r, r - gebuehr))
                trades.append(dict(symbol=symbol, rahmen=rahmen, ziel_r=ziel_r, nur_sweep=nur_sweep,
                                   sweep=bool(sweep.iloc[j]), ts=int(start_ms.iloc[j]), einstieg=e, stop_abst=ds,
                                   stop_atr=ds / atr.iloc[j], r_brutto=r, r_netto=r - gebuehr))
                for kk in rng.choice(pool[jahr.iloc[j]], N_KONTROLLE):
                    ik = int(np.searchsorted(ts, start_ms.iloc[kk]))
                    if ik >= len(ts):
                        continue
                    dk = ds / atr.iloc[j] * atr.iloc[kk]
                    kr.append(bracket(high, low, close, ik, 1, float(c.iloc[kk]), float(ziel_r * dk), n_min, float(dk))[0])
            a = np.array(rs) if rs else np.zeros((0, 2))
            kr = np.array(kr)
            t = np.nan
            if len(a) > 1 and len(kr) > 1:
                t = (a[:, 0].mean() - kr.mean()) / np.sqrt(a[:, 0].var(ddof=1) / len(a) + kr.var(ddof=1) / len(kr))
            zeilen.append(dict(symbol=symbol, rahmen=rahmen, ziel=f"{ziel_r:g} R", auswahl="nur Sweep" if nur_sweep else "alle",
                               n=len(a), gewinner=(a[:, 0] > 0).mean() if len(a) else np.nan,
                               r_brutto=a[:, 0].mean() if len(a) else np.nan, r_netto=a[:, 1].mean() if len(a) else np.nan,
                               r_kontrolle=kr.mean() if len(kr) else np.nan, t_diff=t,
                               stop_atr_median=float(np.median([x["stop_atr"] for x in trades if x["rahmen"] == rahmen
                                                                and x["symbol"] == symbol])) if trades else np.nan))
    return zeilen, trades


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--oos", action="store_true")
    a = ap.parse_args()
    zeilen, trades = [], []
    for rahmen in RAHMEN:
        for sym in ("PF_ETHUSD", "PF_XBTUSD"):
            rng = np.random.default_rng(32)
            z, t = auswerten(sym, rahmen, a.oos, rng)
            zeilen += z
            trades += t
    e = pd.DataFrame(zeilen)
    gegen = {("PF_ETHUSD"): "PF_XBTUSD", "PF_XBTUSD": "PF_ETHUSD"}
    e["treffer_zelle"] = [
        (r.t_diff >= 3) and (r.r_netto > 0) and
        (e[(e.symbol == gegen[r.symbol]) & (e.rahmen == r.rahmen) & (e.ziel == r.ziel) & (e.auswahl == r.auswahl)].r_netto.iloc[0] > 0)
        for r in e.itertuples()]
    pd.set_option("display.width", 220)
    print(e.round(3).to_string(index=False))
    out = RUNS_DIR / (datetime.now(timezone.utc).strftime("%Y%m%d-%H%M") + "_h32_docht_long" + ("_OOS" if a.oos else ""))
    out.mkdir(exist_ok=True)
    e.to_csv(out / "ergebnis.csv", index=False)
    pd.DataFrame(trades).to_csv(out / "trades.csv", index=False)
    print(f"Gespeichert: {out}")


if __name__ == "__main__":
    main()
