"""每天自動抓取 FinMind / FRED 資料，產生 docs/data.json，並視需要發 Telegram 通知。

GitHub Actions 會自動執行這支程式；需要的金鑰放在 GitHub Secrets：
  FINMIND_TOKEN       （必要）FinMind API token
  TELEGRAM_BOT_TOKEN  （選用）Telegram 機器人 token
  TELEGRAM_CHAT_ID    （選用）你的 Telegram chat id
"""
import csv
import datetime as dt
import io
import json
import os
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
TOKEN = os.environ.get("FINMIND_TOKEN", "").strip()
API = "https://api.finmindtrade.com/api/v4/data"
TW_TZ = dt.timezone(dt.timedelta(hours=8))
NOW = dt.datetime.now(TW_TZ)
TODAY = NOW.date()
START = (TODAY - dt.timedelta(days=570)).isoformat()
LOG = []


def log(*a):
    msg = " ".join(str(x) for x in a)
    print(msg)
    LOG.append(msg)


# ---------------------------------------------------------------- 下載工具
def http_get(url, headers=None, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "stock-dashboard/1.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fm(dataset, data_id=None, start=START, end=None):
    """呼叫 FinMind；失敗或沒有權限時回傳空清單，不讓整支程式中斷。"""
    q = {"dataset": dataset, "start_date": start}
    if data_id:
        q["data_id"] = data_id
    if end:
        q["end_date"] = end
    url = API + "?" + urllib.parse.urlencode(q)
    headers = {"Authorization": "Bearer " + TOKEN} if TOKEN else {}
    for attempt in range(3):
        try:
            j = json.loads(http_get(url, headers))
            if j.get("status") == 200:
                return j.get("data", [])
            log(f"[FinMind] {dataset} {data_id or ''}: {j.get('msg')}")
            return []
        except Exception as e:  # 網路錯誤就重試
            log(f"[FinMind] {dataset} {data_id or ''} 第 {attempt + 1} 次失敗: {e}")
            time.sleep(5)
    return []


def fred(series, start=START):
    """FRED 公開 CSV，不需要金鑰。回傳 [(date, value)]。"""
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}&cosd={start}"
    try:
        rows = list(csv.reader(io.StringIO(http_get(url).decode("utf-8"))))[1:]
        return [(r[0], float(r[1])) for r in rows if len(r) > 1 and r[1] not in (".", "")]
    except Exception as e:
        log(f"[FRED] {series} 失敗: {e}")
        return []


def g(row, *keys):
    """欄位大小寫不一致時，依序嘗試。"""
    for k in keys:
        for kk in (k, k.lower(), k.capitalize()):
            if kk in row and row[kk] not in (None, ""):
                return row[kk]
    return None


def ffill(dates, mapping, default=None):
    """依日期對齊；中間缺的用前一天補，開頭缺的用第一筆有值的補。"""
    out, last = [], None
    for d in dates:
        if d in mapping and mapping[d] is not None:
            last = mapping[d]
        out.append(last)
    first = next((v for v in out if v is not None), default)
    return [first if v is None else v for v in out]


# ---------------------------------------------------------------- 個股
def tw_stock(sid, name, light=False, kind="inv"):
    rows = [
        [x["date"], x["open"], x["max"], x["min"], x["close"], round(x["Trading_Volume"] / 1000)]
        for x in fm("TaiwanStockPrice", sid)
        if x.get("close")
    ]
    if len(rows) < 30:
        log(f"{sid} {name} 股價資料不足")
        return None
    dates = [r[0] for r in rows]
    # 三大法人（股 → 張）
    per = {}
    for x in fm("TaiwanStockInstitutionalInvestorsBuySell", sid):
        per.setdefault(x["date"], {})[x["name"]] = round((x["buy"] - x["sell"]) / 1000)
    f, t, d = [], [], []
    for day in dates:
        p = per.get(day, {})
        f.append(p.get("Foreign_Investor", 0) + p.get("Foreign_Dealer_Self", 0))
        t.append(p.get("Investment_Trust", 0))
        dealer = p.get("Dealer_self", 0) + p.get("Dealer_Hedging", 0)
        d.append(dealer if ("Dealer_self" in p or "Dealer_Hedging" in p) else p.get("Dealer", 0))
    # 融資融券（張）
    mg_map, sh_map, lim = {}, {}, None
    for x in sorted(fm("TaiwanStockMarginPurchaseShortSale", sid), key=lambda x: x["date"]):
        mg_map[x["date"]] = x.get("MarginPurchaseTodayBalance")
        sh_map[x["date"]] = x.get("ShortSaleTodayBalance")
        lim = x.get("MarginPurchaseLimit") or lim
    chip = {"f": f, "t": t, "d": d, "mg": ffill(dates, mg_map, 0), "sh": ffill(dates, sh_map, 0)}
    asof = {"price": dates[-1], "inst": max(per) if per else None, "margin": max(mg_map) if mg_map else None}
    if light:  # 反向 ETF：不需要主力大戶與估值資料
        return {"id": sid, "name": name, "cur": "TWD", "kind": kind, "data": rows, "chip": chip, "major": None,
                "risk": None, "asof": asof}
    return {"id": sid, "name": name, "cur": "TWD", "data": rows, "chip": chip, "major": tw_major(sid),
            "risk": tw_risk(sid, dates, lim), "asof": asof}


def tw_risk(sid, dates, lim):
    """風險評分要用的資料：融資限額、當沖量、近 3 年本益比、最新營業現金流。"""
    dtv = {x["date"]: round((g(x, "Volume") or 0) / 1000)
           for x in fm("TaiwanStockDayTrading", sid, start=(TODAY - dt.timedelta(days=60)).isoformat())}
    per = sorted((x["date"], round(x["PER"], 2)) for x in
                 fm("TaiwanStockPER", sid, start=(TODAY - dt.timedelta(days=3 * 366)).isoformat())
                 if x.get("PER") is not None)
    cfo, cfo_date = None, None
    for x in sorted(fm("TaiwanStockCashFlowsStatement", sid, start=(TODAY - dt.timedelta(days=500)).isoformat()),
                    key=lambda x: x["date"]):
        if x.get("type") in ("CashFlowsFromOperatingActivities", "NetCashInflowFromOperatingActivities"):
            cfo, cfo_date = x.get("value"), x["date"]
    tail = dates[-30:]
    return {"mlim": lim, "dt_dates": tail, "dt": [dtv.get(d) for d in tail],
            "per": [[d, v] for d, v in per], "cfo": cfo, "cfo_date": cfo_date}


def tw_major(sid):
    """千張大戶：TaiwanStockHoldingSharesPer 需要付費方案，沒有權限就回傳 None。"""
    rows = fm("TaiwanStockHoldingSharesPer", sid, start=(TODAY - dt.timedelta(days=200)).isoformat())
    if not rows:
        return None
    big = {}
    for x in rows:
        level = str(x.get("HoldingSharesLevel", ""))
        if level.startswith("1,000,001") or level.startswith("more than 1,000,001"):
            big[x["date"]] = big.get(x["date"], 0) + float(x.get("percent") or 0)
    if not big:
        return None
    wk = sorted(big)
    return {"wk": wk, "big": [round(big[k], 2) for k in wk], "mon": [], "dir": [], "br": []}


def us_stock(sid, name):
    rows = []
    for x in fm("USStockPrice", sid):
        c = g(x, "Close")
        if c:
            rows.append([x["date"], g(x, "Open"), g(x, "High"), g(x, "Low"), c, g(x, "Volume") or 0])
    if len(rows) < 30:
        log(f"{sid} {name} 美股資料不足")
        return None
    return {"id": sid, "name": name, "cur": "USD", "data": rows, "chip": None, "major": None}


# ---------------------------------------------------------------- 原物料（金價、油價）
def yahoo(symbol):
    """Yahoo Finance 日線（不需要金鑰）。回傳 [[date, o, h, l, c, v]]。"""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=2y&interval=1d"
    for attempt in range(3):
        try:
            r = json.loads(http_get(url, {"User-Agent": "Mozilla/5.0"}))["chart"]["result"][0]
            off = r["meta"].get("gmtoffset", 0)
            q = r["indicators"]["quote"][0]
            rows = {}
            for i, ts in enumerate(r.get("timestamp") or []):
                c = q["close"][i]
                if c is None:
                    continue
                d = dt.datetime.fromtimestamp(ts + off, dt.timezone.utc).date().isoformat()
                o, h, l = (q[k][i] if q[k][i] is not None else c for k in ("open", "high", "low"))
                rows[d] = [d, round(o, 2), round(h, 2), round(l, 2), round(c, 2), q["volume"][i] or 0]
            return [rows[d] for d in sorted(rows)]
        except Exception as e:
            log(f"[Yahoo] {symbol} 第 {attempt + 1} 次失敗: {e}")
            time.sleep(5)
    return []


def close_only(pairs):
    """只有收盤價時，開高低都用收盤價，成交量為 0。"""
    return [[d, c, c, c, c, 0] for d, c in pairs]


def commodity(kind, name, unit):
    if kind == "gold":
        rows = yahoo("GC=F")
        if len(rows) < 30:  # 備援：FinMind 金價（盤中資料彙整成日線）
            day = {}
            for x in fm("GoldPrice", start=(TODAY - dt.timedelta(days=570)).isoformat()):
                p = g(x, "Price")
                if p:
                    d = str(x["date"])[:10]
                    o = day.get(d)
                    day[d] = [d, o[1], max(o[2], p), min(o[3], p), p, 0] if o else [d, p, p, p, p, 0]
            rows = [day[d] for d in sorted(day)]
    elif kind == "wti":
        rows = yahoo("CL=F")
        if len(rows) < 30:  # 備援：FinMind，再不行用 FRED
            rows = close_only(sorted((x["date"], g(x, "price")) for x in fm("CrudeOilPrices", "WTI") if g(x, "price")))
        if len(rows) < 30:
            rows = close_only(fred("DCOILWTICO"))
    elif kind == "brent":
        rows = yahoo("BZ=F")
        if len(rows) < 30:
            rows = close_only(sorted((x["date"], g(x, "price")) for x in fm("CrudeOilPrices", "Brent") if g(x, "price")))
        if len(rows) < 30:
            rows = close_only(fred("DCOILBRENTEU"))
    else:
        log(f"不認得的原物料 {kind}")
        return None
    rows = [r for r in rows if r[4] and r[4] > 0]  # 去掉 2020 年負油價這類異常值
    if len(rows) < 30:
        log(f"{name} 資料不足")
        return None
    return {"id": kind.upper(), "name": name, "cur": "USD", "kind": "cmd", "pu": unit,
            "data": rows[-380:], "chip": None, "major": None}


# ---------------------------------------------------------------- 大盤
def market():
    tx = {x["date"]: x["close"] for x in fm("TaiwanStockPrice", "TAIEX") if x.get("close")}
    if not tx:
        tx = {x["date"]: x["price"] for x in fm("TaiwanStockTotalReturnIndex", "TAIEX")}
        log("加權指數改用報酬指數")
    dates = sorted(tx)[-380:]
    first = dates[0]

    # 三大法人現貨（元 → 億）
    inst = {}
    for x in fm("TaiwanStockTotalInstitutionalInvestors", start=first):
        inst.setdefault(x["date"], {})[x["name"]] = (x["buy"] - x["sell"]) / 1e8
    SF, ST, SD = [], [], []
    for d in dates:
        p = inst.get(d, {})
        SF.append(round(p.get("Foreign_Investor", 0) + p.get("Foreign_Dealer_Self", 0), 1))
        ST.append(round(p.get("Investment_Trust", 0), 1))
        SD.append(round(p.get("Dealer_self", 0) + p.get("Dealer_Hedging", 0), 1))

    # 外資台指期淨未平倉（口）
    fut = {}
    for x in fm("TaiwanFuturesInstitutionalInvestors", "TX", start=first):
        if "外資" in str(x.get("institutional_investors", "")):
            fut[x["date"]] = x["long_open_interest_balance_volume"] - x["short_open_interest_balance_volume"]

    # 匯率
    fx = {}
    for x in fm("TaiwanExchangeRate", "USD", start=first):
        b, s = x.get("spot_buy") or 0, x.get("spot_sell") or 0
        if b > 0 and s > 0:
            fx[x["date"]] = round((b + s) / 2, 3)

    # 大盤融資融券（張）與融資維持率
    mg, sh = {}, {}
    for x in fm("TaiwanStockTotalMarginPurchaseShortSale", start=first):
        if x["name"] == "MarginPurchase":
            mg[x["date"]] = x["TodayBalance"]
        elif x["name"] == "ShortSale":
            sh[x["date"]] = x["TodayBalance"]
    maint = {}
    for x in fm("TaiwanTotalExchangeMarginMaintenance", start=first):  # 付費方案
        v = next((val for k, val in x.items() if k != "date" and isinstance(val, (int, float))), None)
        if v:
            maint[x["date"]] = round(v, 1)

    # 選擇權 P/C 比（未平倉量），只抓近 45 天以免資料量太大
    pcr, oi = {}, {}
    for x in fm("TaiwanOptionDaily", "TXO", start=(TODAY - dt.timedelta(days=45)).isoformat()):
        if x.get("trading_session") not in (None, "position"):
            continue
        cp = str(x.get("call_put", "")).lower()
        side = "p" if cp in ("put", "賣權") else "c" if cp in ("call", "買權") else None
        if side:
            oi.setdefault(x["date"], {"p": 0, "c": 0})[side] += x.get("open_interest") or 0
    for d, v in oi.items():
        if v["c"]:
            pcr[d] = round(v["p"] / v["c"], 3)

    # 台指期夜盤：近月合約的 after_market
    night = []
    rows = [x for x in fm("TaiwanFuturesDaily", "TX", start=(TODAY - dt.timedelta(days=90)).isoformat())
            if x.get("trading_session") == "after_market" and "/" not in str(x.get("contract_date"))]
    byday = {}
    for x in rows:
        if x["date"] not in byday or str(x["contract_date"]) < str(byday[x["date"]]["contract_date"]):
            byday[x["date"]] = x
    for d in sorted(byday):
        x = byday[d]
        night.append([d, x["close"], round(x.get("spread_per") or 0, 2)])

    taiex = [tx[d] for d in dates]
    return {
        "dates": dates, "taiex": taiex,
        "F": ffill(dates, fut, 0), "FX": ffill(dates, fx, None),
        "SF": SF, "ST": ST, "SD": SD, "EF": [0] * len(dates),
        "mg": ffill(dates, mg, None), "sh": ffill(dates, sh, None),
        "maint": [maint.get(d) for d in dates] if maint else [],
        "pcr": [pcr.get(d) for d in dates],
    }, night


def us_series(fm_id, fred_id):
    rows = [(x["date"], g(x, "Close")) for x in fm("USStockPrice", fm_id, start=(TODAY - dt.timedelta(days=200)).isoformat())]
    rows = [r for r in rows if r[1]]
    if len(rows) < 20 and fred_id:
        rows = fred(fred_id, (TODAY - dt.timedelta(days=200)).isoformat())
    return [[d, round(v, 2)] for d, v in rows]


def risk(night):
    dxy = us_series("DX-Y.NYB", None)
    name = "美元指數 DXY"
    if len(dxy) < 20:
        dxy, name = [[d, round(v, 2)] for d, v in fred("DTWEXBGS", (TODAY - dt.timedelta(days=200)).isoformat())], "美元廣義指數"
    return {
        "vix": us_series("^VIX", "VIXCLS"),
        "spx": us_series("^GSPC", "SP500"),
        "ndx": us_series("^IXIC", "NASDAQCOM"),
        "sox": us_series("^SOX", None),
        "dxy": dxy, "dxyName": name,
        "us10y": [[d, v] for d, v in fred("DGS10", (TODAY - dt.timedelta(days=200)).isoformat())],
        "night": night,
    }


def retail_mtx(dates):
    """小台散戶多空比（%）＝ −三大法人小台淨未平倉 ÷ 小台全市場未平倉。正數＝散戶偏多。"""
    first = dates[0]
    inst = {}
    for x in fm("TaiwanFuturesInstitutionalInvestors", "MTX", start=first):
        inst[x["date"]] = inst.get(x["date"], 0) + (x.get("long_open_interest_balance_volume") or 0) \
            - (x.get("short_open_interest_balance_volume") or 0)
    rows = fm("TaiwanFuturesDaily", "MTX", start=first)
    if any(x.get("trading_session") == "position" for x in rows):
        rows = [x for x in rows if x.get("trading_session") == "position"]
    oi = {}
    for x in rows:
        oi[x["date"]] = oi.get(x["date"], 0) + (x.get("open_interest") or 0)
    out = [round(-inst[d] / oi[d] * 100, 2) if d in inst and oi.get(d) else None for d in dates]
    if not any(v is not None for v in out):
        log("小台散戶多空比沒有資料")
    return out


def etfs(dates, key="etfs"):
    out, flow = [], [0.0] * len(dates)
    pos = {d: i for i, d in enumerate(dates)}
    for sid, name in CFG.get(key, []):
        px = {x["date"]: (x["close"], round(x["Trading_Volume"] / 1000)) for x in fm("TaiwanStockPrice", sid, start=dates[0]) if x.get("close")}
        if not px:
            out.append({"id": sid, "name": name, "data": [], "shares": []})
            continue
        sh = {x["date"]: x.get("NumberOfSharesIssued") for x in fm("TaiwanStockShareholding", sid, start=dates[0])}
        ds = sorted(px)
        shares = ffill(ds, sh, None)
        data = [[d, px[d][0], px[d][1]] for d in ds]
        for i in range(1, len(ds)):
            if shares[i] and shares[i - 1] and ds[i] in pos:
                flow[pos[ds[i]]] += (shares[i] - shares[i - 1]) * px[ds[i]][0] / 1e8
        holders = None
        hp = fm("TaiwanStockHoldingSharesPer", sid, start=(TODAY - dt.timedelta(days=120)).isoformat())  # 付費方案
        if hp:
            tot = {}
            for x in hp:
                if str(x.get("HoldingSharesLevel", "")).lower() == "total":
                    tot[x["date"]] = x.get("people")
            holders = [[d, tot[d]] for d in sorted(tot)] or None
        out.append({"id": sid, "name": name, "data": data, "shares": shares, "holders": holders,
                    "premium": None, "growth": None})
    return out, [round(v, 1) for v in flow]


# ---------------------------------------------------------------- 總體經濟
def monthly(series, how):
    rows = fred(series, (TODAY - dt.timedelta(days=800)).isoformat())
    m = {}
    for d, v in rows:
        m[d[:7]] = v  # 同月取最後一筆
    keys = sorted(m)
    vals = [m[k] for k in keys]
    if how == "yoy":
        keys, vals = keys[12:], [round((vals[i] / vals[i - 12] - 1) * 100, 1) for i in range(12, len(vals))]
    elif how == "diff":
        keys, vals = keys[1:], [round(vals[i] - vals[i - 1]) for i in range(1, len(vals))]
    return keys[-12:], vals[-12:]


def econ():
    out = []
    for k, n, u, sid, how in [
        ("cpi", "美國 CPI 年增率", "%", "CPIAUCSL", "yoy"),
        ("ppi", "美國 PPI 年增率", "%", "PPIFIS", "yoy"),
        ("nfp", "美國非農新增就業", "千人", "PAYEMS", "diff"),
        ("ffr", "聯邦基金利率上限", "%", "DFEDTARU", "last"),
    ]:
        m, v = monthly(sid, how)
        if v:
            out.append({"k": k, "n": n, "u": u, "m": m, "v": v})
    tw = CFG["tw_econ"]
    for k, n, u in [("exp", "台灣出口年增率", "%"), ("pmi", "台灣製造業 PMI", "")]:
        out.append({"k": k, "n": n, "u": u, "m": tw[k]["m"], "v": tw[k]["v"]})
    return out


# ---------------------------------------------------------------- 自動掃描 & 通知
def streak(a):
    if not a or a[-1] == 0:
        return 0
    s, n = (1 if a[-1] > 0 else -1), 0
    for v in reversed(a):
        if (v > 0) - (v < 0) != s:
            break
        n += 1
    return n * s


def scan(stocks):
    hits = []
    for st in stocks:
        c = st.get("chip")
        rows = st["data"]
        if not c or len(rows) < 61 or st.get("kind") in ("inv", "lev"):
            continue
        closes = [r[4] for r in rows]
        vols = [r[5] for r in rows]
        ma60 = sum(closes[-60:]) / 60
        vma5 = sum(vols[-6:-1]) / 5
        conds = {
            "外資連買3天": streak(c["f"]) >= 3,
            "投信連買3天": streak(c["t"]) >= 3,
            "站上季線": closes[-1] > ma60,
            "成交量放大": vma5 > 0 and vols[-1] > 1.5 * vma5,
            "融資未暴增": bool(c["mg"][-6]) and c["mg"][-1] / c["mg"][-6] - 1 < 0.05,
        }
        if all(conds.values()):
            hits.append(f"{st['name']}（{st['id']}）收盤 {closes[-1]}")
    return hits


def telegram(text):
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not tok or not chat:
        log("沒有設定 Telegram，略過通知")
        return
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=30)
        log("Telegram 通知已送出")
    except Exception as e:
        log(f"Telegram 失敗: {e}")


def main():
    if not TOKEN:
        log("警告：沒有 FINMIND_TOKEN，會用未登入的較低次數限制")
    failed = []

    def keep(s, label):
        if not s:
            failed.append(label)
        return s

    stocks = [s for s in (keep(tw_stock(i, n), n) for i, n in CFG["tw_stocks"]) if s]
    stocks += [s for s in (keep(us_stock(i, n), n) for i, n in CFG["us_stocks"]) if s]
    stocks += [s for s in (keep(commodity(*c), c[1]) for c in CFG.get("commodities", [])) if s]
    stocks += [s for s in (keep(tw_stock(i, n, light=True), n) for i, n in CFG.get("inverse_etfs", [])) if s]
    stocks += [s for s in (keep(tw_stock(i, n, light=True, kind="lev"), n) for i, n in CFG.get("leveraged_etfs", [])) if s]
    mk, night = market()
    etf_list, flow = etfs(mk["dates"])
    mk["EF"] = flow
    inv_list, inv_flow = etfs(mk["dates"], "inverse_etfs")
    mk["IF"] = inv_flow
    lev_list, lev_flow = etfs(mk["dates"], "leveraged_etfs")
    mk["LF"] = lev_flow
    mk["RT"] = retail_mtx(mk["dates"])
    lamp = CFG["tw_econ"]["lamp"]
    data = {
        "updated": NOW.strftime("%Y-%m-%d %H:%M"),
        "updated_at": NOW.isoformat(timespec="seconds"),
        "failed": failed,
        "stocks": stocks,
        "market": mk,
        "risk": risk(night),
        "etfs": etf_list,
        "inverse": inv_list,
        "leveraged": lev_list,
        "econ": econ(),
        "lamp": {"m": lamp["m"], "v": lamp["v"]},
        "events": CFG["events"],
        "twEconManual": True,
        "log": LOG[-50:],
    }
    out = os.path.join(ROOT, "docs", "data.json")
    with open(out, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, separators=(",", ":"))
    log(f"已寫入 {out}：{len(stocks)} 檔股票，{len(mk['dates'])} 個交易日")

    # 通知：選股命中 + 重要數據即將公布
    msgs = []
    hits = scan(stocks)
    if hits:
        msgs.append("【選股通知】符合 外資連買3天、投信連買3天、站上季線、量增、融資未暴增：\n" + "\n".join(hits))
    days = CFG.get("notify_days", 3)
    for d, tm, region, name, _ in CFG["events"]:
        k = (dt.date.fromisoformat(d) - TODAY).days
        if 0 <= k <= days:
            when = "今天" if k == 0 else "明天" if k == 1 else f"{k} 天後"
            msgs.append(f"【數據提醒】{when} {d} {tm} {'美國' if region == '美' else '台灣'}{name}")
    if msgs and os.environ.get("SEND_NOTIFY", "1") == "1":
        telegram("\n\n".join(msgs))


if __name__ == "__main__":
    main()
