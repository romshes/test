"""Build a single self-contained HTML results explorer from dashboard/data/results.json.

    python dashboard/standalone/build.py   ->  dashboard/kalshi-results.html

Trades are packed into compact columns and embedded, so the page recomputes every
figure in the browser (filters, fee multiplier, bootstrap CIs) and works offline.
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SRC = ROOT / "data" / "results.json"
OUT = ROOT / "kalshi-results.html"


def pack(d: dict) -> dict:
    trades = d["trades"]
    strat_keys = [s["key"] for s in d["strategies"]]
    cats, events, series, reasons, markets, mindex = [], [], [], [], [], {}

    def idx(lst, v):
        try:
            return lst.index(v)
        except ValueError:
            lst.append(v)
            return len(lst) - 1

    for t in trades:
        if t["ticker"] not in mindex:
            mindex[t["ticker"]] = len(markets)
            markets.append([t["ticker"], idx(events, t["event"]), idx(series, t["series"]),
                            idx(cats, t["category"]), t["title"], 1 if t["result"] == "yes" else 0])
    cols = {k: [] for k in "s m sd sg e x ep xp c co f g h r mk".split()}
    for t in trades:
        cols["s"].append(strat_keys.index(t["strategy"]))
        cols["m"].append(mindex[t["ticker"]])
        cols["sd"].append(1 if t["side"] == "yes" else 0)
        cols["sg"].append(t["signal"])
        cols["e"].append(t["entry_ts"])
        cols["x"].append(t["exit_ts"])
        cols["ep"].append(round(t["entry_price"], 4))
        cols["xp"].append(round(t["exit_price"], 4))
        cols["c"].append(t["contracts"])
        cols["co"].append(round(t["cost"], 2))
        cols["f"].append(round(t["fees"], 2))
        cols["g"].append(round(t["gross_pnl"], 2))
        cols["h"].append(round(t["hold_h"], 1))
        cols["r"].append(idx(reasons, t["exit_reason"]))
        cols["mk"].append(1 if t["maker"] else 0)

    strategies = [{k: s[k] for k in ("key", "name", "family", "description", "params")} |
                  {"ref": {p: {m: s["metrics"][p][m].get("roi") for m in ("net", "gross")} for p in ("all", "is", "oos")}}
                  for s in d["strategies"]]
    return {
        "generated_at": d["generated_at"], "config": d["config"],
        "data": {k: v for k, v in d["data"].items() if k != "fetch"},
        "strategies": strategies, "sweeps": d["sweeps"], "calibration": d["calibration"],
        "assumptions": d["assumptions"], "cats": cats, "events": events, "series": series,
        "reasons": reasons, "markets": markets, "t": cols,
    }


def main():
    d = json.loads(SRC.read_text())
    payload = json.dumps(pack(d), separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    html = (HERE / "template.html").read_text().replace("/*__DATA__*/null", payload)
    OUT.write_text(html)
    print(f"wrote {OUT} ({OUT.stat().st_size/1024:.0f} KB)")


if __name__ == "__main__":
    main()
