"""Trading212 AutoBot 3.3 – jeden plik.

Uruchomienie: kliknij dwa razy AutoBot.pyw (albo: python AutoBot.pyw).
Wymaga tylko Pythona 3.9+ (bez dodatkowych bibliotek).
To narzędzie, nie porada inwestycyjna – automatyczny handel może przynieść straty.
"""
import base64
import json
import math
import os
import queue
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime

APP = "Trading212 AutoBot"
VERSION = "3.3"

# =============================================================================
# Tryby gry
# =============================================================================
PROFILES = {
    "ostrozna": {
        "volume_mult": 2.0, "ema_period": 20, "rsi_max": 72,
        "trail_pct": 2.5, "stop_loss_pct": 3.5, "take_profit_pct": 6.0,
        "max_positions": 3, "daily_loss_pct": 5.0, "cooldown_min": 15,
        "scan_minutes": 15, "batch": 30, "max_candle_age_min": 40,
    },
    "agresywna": {
        "volume_mult": 1.5, "ema_period": 12, "rsi_max": 80,
        "trail_pct": 1.5, "stop_loss_pct": 2.5, "take_profit_pct": 4.0,
        "max_positions": 5, "daily_loss_pct": 10.0, "cooldown_min": 5,
        "scan_minutes": 5, "batch": 60, "max_candle_age_min": 40,
    },
}
DEFAULT_STRATEGY = PROFILES["ostrozna"]

US_STOCKS = ["AAPL_US_EQ", "MSFT_US_EQ", "NVDA_US_EQ", "AMD_US_EQ", "AMZN_US_EQ",
             "META_US_EQ", "TSLA_US_EQ", "GOOGL_US_EQ", "NFLX_US_EQ", "AVGO_US_EQ",
             "SPY_US_EQ", "QQQ_US_EQ"]


# =============================================================================
# API Trading 212
# =============================================================================
class T212Error(Exception):
    pass


class T212Client:
    URLS = {"demo": "https://demo.trading212.com/api/v0",
            "live": "https://live.trading212.com/api/v0"}

    def __init__(self, api_key, api_secret, env="demo", auth="basic"):
        api_key = "".join((api_key or "").split())
        api_secret = "".join((api_secret or "").split())
        self.env = env
        self.base = self.URLS[env]
        if auth == "legacy" or not api_secret:
            self.auth = api_key
        else:
            self.auth = "Basic " + base64.b64encode(f"{api_key}:{api_secret}".encode()).decode()
        self._last = {}
        self._lock = threading.Lock()

    def _wait(self, key, interval):
        with self._lock:
            delay = interval - (time.time() - self._last.get(key, 0))
            if delay > 0:
                time.sleep(delay)
            self._last[key] = time.time()

    def _req(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", self.auth)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read().decode()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="ignore")[:200]
            if e.code == 401:
                raise T212Error(f"401 – klucz/sekret nie pasuje do konta {self.env.upper()}. {msg}") from e
            if e.code == 403:
                raise T212Error(f"403 – brak uprawnień klucza albo blokada IP. {msg}") from e
            if e.code == 429:
                raise T212Error("429 – za dużo zapytań, spróbuję za chwilę.") from e
            raise T212Error(f"HTTP {e.code}: {msg}") from e
        except urllib.error.URLError as e:
            raise T212Error(f"Brak połączenia z Trading 212: {e.reason}") from e

    def summary(self):
        self._wait("summary", 5.5)
        return self._req("GET", "/equity/account/summary") or {}

    def positions(self):
        self._wait("positions", 1.2)
        res = self._req("GET", "/equity/positions") or []
        out = {}
        for p in res if isinstance(res, list) else [res]:
            t = (p.get("instrument") or {}).get("ticker") or p.get("ticker")
            if t:
                out[t] = p
        return out

    def instruments(self):
        self._wait("instruments", 51)
        return self._req("GET", "/equity/metadata/instruments") or []

    def market_order(self, ticker, quantity):
        self._wait("order", 1.3)
        return self._req("POST", "/equity/orders/market", {"ticker": ticker, "quantity": quantity})


def detect_connection(api_key, api_secret, log=print):
    """Sprawdza DEMO i PRAWDZIWE oraz oba typy klucza. Zwraca (env, auth, summary)."""
    tried = []
    combos = [("live", "basic"), ("demo", "basic"), ("live", "legacy"), ("demo", "legacy")]
    if not "".join((api_secret or "").split()):
        combos = [("live", "legacy"), ("demo", "legacy")]
    for env, auth in combos:
        try:
            s = T212Client(api_key, api_secret, env, auth)._req("GET", "/equity/account/summary")
            return env, auth, s or {}
        except T212Error as e:
            tried.append(f"{env}/{auth}: {e}")
            if "Brak połączenia" in str(e):
                break
        time.sleep(1.2)
    for t in tried:
        log("   " + t)
    return None, None, None


# =============================================================================
# Dane rynkowe (Yahoo Finance) i przeliczanie walut
# =============================================================================
_SUFFIX = {"l": ".L", "d": ".DE", "p": ".PA", "a": ".AS", "m": ".MI",
           "e": ".MC", "s": ".SW", "b": ".BR"}


def yahoo_symbol(t212_ticker):
    """AAPL_US_EQ -> AAPL, VUSAl_EQ -> VUSA.L, EXSAd_EQ -> EXSA.DE."""
    t = t212_ticker
    if t.endswith("_US_EQ"):
        return t[:-6].replace(".", "-")
    if t.endswith("_EQ"):
        base = t[:-3]
        if len(base) > 1 and base[-1] in _SUFFIX:
            return base[:-1] + _SUFFIX[base[-1]]
        return base
    return t.split("_")[0]


def parse_ticker_line(line):
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if "=" in line:
        t, y = [x.strip() for x in line.split("=", 1)]
        return t, y
    t = line.split()[0]
    return t, yahoo_symbol(t)


def _http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def fetch_chart(symbol, interval="15m", rng="5d"):
    """Zwraca (świece, meta). Świece: dict(t,o,h,l,c,v); meta: price, prev_close, currency."""
    data = _http_json(f"https://query1.finance.yahoo.com/v8/finance/chart/"
                      f"{urllib.parse.quote(symbol)}?interval={interval}&range={rng}")
    res = (data.get("chart") or {}).get("result")
    if not res:
        raise ValueError(f"brak danych dla {symbol}")
    res = res[0]
    m = res.get("meta") or {}
    q = (res.get("indicators") or {}).get("quote", [{}])[0]
    candles = []
    for i, t in enumerate(res.get("timestamp") or []):
        try:
            vals = [q[k][i] for k in ("open", "high", "low", "close", "volume")]
        except (KeyError, IndexError):
            continue
        if None in vals:
            continue
        o, h, l, c, v = vals
        candles.append({"t": t, "o": o, "h": h, "l": l, "c": c, "v": v})
    meta = {"price": m.get("regularMarketPrice") or (candles[-1]["c"] if candles else None),
            "prev_close": m.get("chartPreviousClose") or m.get("previousClose"),
            "currency": m.get("currency")}
    return candles, meta


class YahooSource:
    """Prawdziwe notowania (opóźnienie zwykle do kilku minut)."""
    name = "Yahoo Finance"

    def __init__(self):
        self._fx = {}

    def chart(self, t212, ysym):
        return fetch_chart(ysym, "15m", "5d")

    def quote(self, t212, ysym):
        candles, meta = fetch_chart(ysym, "5m", "1d")
        price, prev = meta.get("price"), meta.get("prev_close")
        chg = (price / prev - 1) * 100 if price and prev else None
        return {"price": price, "chg": chg, "currency": meta.get("currency")}

    def fx(self, cur, acc):
        """Mnożnik: cena w walucie instrumentu -> waluta konta."""
        if not cur or not acc:
            return 1.0
        mult = 1.0
        if cur in ("GBp", "GBX"):
            cur, mult = "GBP", 0.01
        if cur.upper() == acc.upper():
            return mult
        key = (cur, acc)
        hit = self._fx.get(key)
        if hit and time.time() - hit[1] < 3600:
            return hit[0] * mult
        _, meta = fetch_chart(f"{cur}{acc}=X", "1d", "5d")
        rate = float(meta["price"])
        self._fx[key] = (rate, time.time())
        return rate * mult


# =============================================================================
# Giełda testowa (symulator rynku do trybu testowego)
# =============================================================================
TREND = {"Mocne spadki": -2, "Spadki": -1, "Bok": 0, "Wzrosty": 1, "Mocne wzrosty": 2}
VOLAT = {"Niska": 0.002, "Średnia": 0.004, "Wysoka": 0.008}
SPIKES = {"Rzadko": 0.02, "Średnio": 0.05, "Często": 0.10}
SPEED = {"Normalnie (1×)": 1, "Szybko (10×)": 10, "Bardzo szybko (60×)": 60, "Turbo (300×)": 300}


class MarketSim:
    """Sztuczna giełda: ceny, wolumen i skoki wolumenu wg ustawień."""
    name = "Giełda testowa"

    def __init__(self, trend="Bok", volat="Średnia", spikes="Średnio", speed="Bardzo szybko (60×)",
                 seed=None):
        self.rng = random.Random(seed)
        self.series = {}
        self.lock = threading.Lock()
        self.t0 = time.time()
        self.sim_elapsed = 0.0
        self.set(trend, volat, spikes, speed)

    def set(self, trend, volat, spikes, speed):
        with self.lock:
            self._advance()
            self.trend = TREND.get(trend, 0)
            self.vol = VOLAT.get(volat, 0.004)
            self.p_spike = SPIKES.get(spikes, 0.05)
            self.speed = SPEED.get(speed, 60) if isinstance(speed, str) else speed

    def _advance(self):
        now = time.time()
        self.sim_elapsed += (now - self.t0) * getattr(self, "speed", 1)
        self.t0 = now

    def _next(self, prev):
        r = self.rng
        spike = r.random() < self.p_spike
        move = self.trend * 0.0008 + self.vol * r.gauss(0, 1)
        if spike:
            move += self.vol * 1.6 * (1 if r.random() < 0.65 else -1)
        o = prev["c"]
        c = max(0.5, o * math.exp(move))
        h = max(o, c) * (1 + abs(r.gauss(0, 1)) * self.vol / 2)
        lo = min(o, c) * (1 - abs(r.gauss(0, 1)) * self.vol / 2)
        v = 1000 * (1 + 0.25 * abs(r.gauss(0, 1))) * (r.uniform(2.2, 4.0) if spike else 1)
        return {"o": o, "h": h, "l": lo, "c": c, "v": v}

    def _ensure(self, t):
        self._advance()
        s = self.series.get(t)
        if s is None:
            p = self.rng.uniform(20, 300)
            s = [{"o": p, "h": p, "l": p, "c": p, "v": 1000}]
            while len(s) < 80:
                s.append(self._next(s[-1]))
            self.series[t] = s
            self.series[t + "#start"] = [{"n": int(self.sim_elapsed // 900)}]
        start = self.series[t + "#start"][0]["n"]
        target = 80 + int(self.sim_elapsed // 900) - start
        while len(s) < target:
            s.append(self._next(s[-1]))
        if len(s) > 400:
            del s[:-300]
        return s

    def chart(self, t212, ysym=None):
        with self.lock:
            s = self._ensure(t212)
            now = time.time()
            n = len(s)
            candles = [dict(c, t=now - (n - 1 - i) * 900) for i, c in enumerate(s)]
        prev = candles[-27]["c"] if n > 27 else candles[0]["c"]
        return candles, {"price": candles[-1]["c"], "prev_close": prev, "currency": None}

    def quote(self, t212, ysym=None):
        candles, meta = self.chart(t212)
        return {"price": meta["price"], "chg": (meta["price"] / meta["prev_close"] - 1) * 100,
                "currency": None}

    def fx(self, cur, acc):
        return 1.0


# =============================================================================
# Wskaźniki i sygnały
# =============================================================================
def ema(values, period):
    if len(values) < period:
        return None
    k = 2 / (period + 1)
    e = sum(values[:period]) / period
    for v in values[period:]:
        e = v * k + e * (1 - k)
    return e


def rsi(values, period=14):
    if len(values) <= period:
        return None
    gains = losses = 0.0
    for i in range(1, period + 1):
        d = values[i] - values[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / period, losses / period
    for i in range(period + 1, len(values)):
        d = values[i] - values[i - 1]
        ag = (ag * (period - 1) + max(d, 0)) / period
        al = (al * (period - 1) + max(-d, 0)) / period
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def entry_signal(candles, s=DEFAULT_STRATEGY):
    """Ocena ostatniej ZAMKNIĘTEJ świecy. Zwraca (kupić?, powód, siła)."""
    if len(candles) < 30:
        return False, "za mało danych", 0
    closed = candles[:-1]
    last = closed[-1]
    if (time.time() - last["t"]) / 60 > s["max_candle_age_min"] + 15:
        return False, "rynek zamknięty", 0
    closes = [c["c"] for c in closed]
    vols = [c["v"] for c in closed[-21:-1]]
    avg_v = sum(vols) / len(vols) if vols else 0
    e = ema(closes, s["ema_period"])
    r = rsi(closes)
    if not avg_v or e is None or r is None:
        return False, "brak wskaźników", 0
    vm = last["v"] / avg_v
    info = f"wolumen {vm:.1f}×, RSI {r:.0f}"
    if vm < s["volume_mult"]:
        return False, f"spokojnie ({info})", vm
    if last["c"] <= last["o"]:
        return False, f"skok wolumenu, ale spadek ({info})", vm
    if last["c"] <= e:
        return False, f"pod średnią – brak trendu ({info})", vm
    if r > s["rsi_max"]:
        return False, f"za drogo – RSI wysoko ({info})", vm
    return True, f"skok wolumenu + trend w górę ({info})", vm


def exit_signal(pos, price, s=DEFAULT_STRATEGY):
    entry, high = pos["entry"], max(pos["high"], price)
    change = (price / entry - 1) * 100
    drop = (1 - price / high) * 100
    if change <= -s["stop_loss_pct"]:
        return True, f"stop-loss {change:.2f}%"
    if s["take_profit_pct"] and change >= s["take_profit_pct"]:
        return True, f"cel zysku +{change:.2f}%"
    if high > entry * 1.004 and drop >= s["trail_pct"]:
        return True, f"trailing stop – {drop:.2f}% od szczytu (wynik {change:+.2f}%)"
    return False, f"trzymam ({change:+.2f}%)"


def floor_qty(q, decimals):
    f = 10 ** decimals
    return math.floor(q * f + 1e-9) / f


# =============================================================================
# Silnik bota
# =============================================================================
class BotEngine:
    """Zarządza tylko pozycjami, które sam otworzył (state.json).

    event(kind, text): kind = "buy" | "sell" | "loss" | "wait" | "info" | "error"
    detail(text): szczegółowy dziennik
    """

    def __init__(self, cfg, state_path, event, detail=None, client=None, source=None):
        self.cfg = cfg
        self.s = {**PROFILES.get(cfg.get("profile", "ostrozna"), DEFAULT_STRATEGY),
                  **cfg.get("strategy", {})}
        self.mode = cfg.get("mode", "test")          # test | demo | live
        self.c = client
        self.src = source or (MarketSim() if self.mode == "test" else YahooSource())
        self.state_path = state_path
        self.event = event
        self.detail = detail or (lambda m: None)
        self.stop_event = threading.Event()
        self.lock = threading.RLock()
        self.quotes = {}
        self.portfolio = None
        self.account = {"currency": cfg.get("currency", "PLN") if self.mode == "test" else None}
        self.state = self._load()
        if self.mode == "test" and self.state["positions"]:
            # ceny giełdy testowej są losowane od nowa – stare pozycje testowe nie mają sensu
            self.state["positions"] = {}

    # --- stan ----------------------------------------------------------------
    def _load(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {}
        for k, v in (("positions", {}), ("cooldown", {}), ("day", str(date.today())),
                     ("realized_today", 0.0), ("profits_total", 0.0), ("losses_total", 0.0),
                     ("trades", []), ("scan_ptr", 0)):
            st.setdefault(k, v)
        return st

    def save(self):
        with self.lock:
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.state, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.state_path)

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(self.state)), dict(self.quotes), dict(self.account)

    # --- pieniądze -------------------------------------------------------------
    @property
    def budget(self):
        return float(self.cfg["budget"])

    def vault_on(self):
        return bool(self.cfg.get("vault", True))

    def vault(self):
        return self.state["profits_total"] if self.vault_on() else 0.0

    def capital(self):
        """Kwota, którą bot może obracać: kwota do gry − straty (+ zyski, gdy skarbiec wyłączony)."""
        cap = self.budget + self.state["losses_total"]
        if not self.vault_on():
            cap += self.state["profits_total"]
        return max(0.0, cap)

    def invested(self):
        return sum(p["cost"] for p in self.state["positions"].values())

    def tickers(self):
        out = []
        for line in self.cfg.get("tickers", []):
            p = parse_ticker_line(line)
            if p:
                out.append(p)
        return out

    # --- sprzedaż ----------------------------------------------------------------
    def manage_exits(self):
        if not self.state["positions"]:
            return
        broker = self.c.positions() if self.mode != "test" else {}
        ymap = dict(self.tickers())
        changed = False
        for t, pos in list(self.state["positions"].items()):
            if self.mode == "test":
                try:
                    price = self.src.chart(t, ymap.get(t))[1]["price"]
                except Exception as e:  # noqa: BLE001
                    self.detail(f"{t}: brak ceny ({e})")
                    continue
                avail = pos["qty"]
            else:
                bp = broker.get(t)
                if not bp:
                    self.event("info", f"{pos.get('name', t)} – pozycji nie ma już na koncie, usuwam z bota.")
                    with self.lock:
                        del self.state["positions"][t]
                    changed = True
                    continue
                price = float(bp.get("currentPrice") or 0)
                avail = float(bp.get("quantityAvailableForTrading", bp.get("quantity", 0)) or 0)
                if price > 0 and not pos.get("synced"):
                    avg = float(bp.get("averagePricePaid") or 0)
                    if avg > 0:
                        pos["entry"] = avg
                        pos["high"] = max(avg, price)
                    pos["synced"] = True
            if price <= 0:
                continue
            with self.lock:
                pos["high"] = max(pos["high"], price)
                pos["last"] = price
                self.quotes.setdefault(t, {})["price"] = price
            sell, why = exit_signal(pos, price, self.s)
            if not sell:
                continue
            qty = floor_qty(min(pos["qty"], avail), self.cfg.get("qty_decimals", 4))
            if qty <= 0:
                self.detail(f"{t}: chcę sprzedać ({why}), ale brak dostępnych akcji")
                continue
            if self.mode != "test":
                try:
                    self.c.market_order(t, -qty)
                except T212Error as e:
                    self.event("error", f"Nie udało się sprzedać {t}: {e}")
                    continue
            pnl = pos["cost"] * (price / pos["entry"] - 1) * (qty / pos["qty"])
            cur = self.account.get("currency") or ""
            name = pos.get("name", t)
            with self.lock:
                self.state["realized_today"] += pnl
                if pnl >= 0:
                    self.state["profits_total"] += pnl
                else:
                    self.state["losses_total"] += pnl
                self.state["trades"].append({
                    "czas": datetime.now().strftime("%Y-%m-%d %H:%M"), "ticker": t,
                    "kupno": round(pos["entry"], 4), "sprzedaz": round(price, 4),
                    "ilosc": qty, "wynik": round(pnl, 2), "powod": why})
                self.state["trades"] = self.state["trades"][-500:]
                del self.state["positions"][t]
                self.state["cooldown"][t] = time.time()
            changed = True
            if pnl >= 0:
                dest = " → skarbiec" if self.vault_on() else ""
                self.event("sell", f"Sprzedałem {name}: +{pnl:.2f} {cur}{dest} ({why})")
            else:
                self.event("loss", f"Straciłem na {name}: {pnl:.2f} {cur} ({why})")
        if changed or self.state["positions"]:
            self.save()

    # --- kupno -------------------------------------------------------------------
    def scan_entries(self):
        with self.lock:
            if self.state["day"] != str(date.today()):
                self.state["day"] = str(date.today())
                self.state["realized_today"] = 0.0
        if self.state["realized_today"] <= -self.budget * self.s["daily_loss_pct"] / 100:
            self.event("wait", "Czekamy – dzienny limit straty osiągnięty, dziś już nie kupuję.")
            return
        slots = int(self.s["max_positions"]) - len(self.state["positions"])
        if slots <= 0:
            self.event("wait", "Czekamy – wszystkie pozycje zajęte, pilnuję sprzedaży.")
            return
        capital = self.capital()
        per_trade = capital / int(self.s["max_positions"])
        free = capital - self.invested()
        if free < 5:
            self.event("wait", "Czekamy – cała kwota do gry jest w pozycjach.")
            return
        tick = self.tickers()
        if not tick:
            self.event("wait", "Czekamy – lista spółek jest pusta.")
            return
        batch = min(len(tick), int(self.s["batch"]))
        start = self.state["scan_ptr"] % len(tick)
        chosen = [tick[(start + i) % len(tick)] for i in range(batch)]
        self.state["scan_ptr"] = (start + batch) % len(tick)

        candidates, checked, closed = [], 0, 0
        for t, ysym in chosen:
            if self.stop_event.is_set():
                return
            if t in self.state["positions"]:
                continue
            if time.time() - self.state["cooldown"].get(t, 0) < self.s["cooldown_min"] * 60 / self._speed():
                continue
            try:
                candles, meta = self.src.chart(t, ysym)
            except Exception as e:  # noqa: BLE001
                self.detail(f"{t} ({ysym}): brak danych – {e}")
                continue
            checked += 1
            ok, why, strength = entry_signal(candles, self.s)
            if why == "rynek zamknięty":
                closed += 1
            price, prev = meta.get("price"), meta.get("prev_close")
            with self.lock:
                self.quotes[t] = {"price": price, "chg": (price / prev - 1) * 100 if price and prev else None,
                                  "vol": strength, "signal": "KUPUJ" if ok else why.split(" (")[0],
                                  "currency": meta.get("currency")}
            self.detail(f"{t}: {'SYGNAŁ' if ok else 'pomijam'} – {why}")
            if ok:
                candidates.append((strength, t, ysym, candles, meta))

        bought = 0
        if candidates:
            candidates.sort(key=lambda x: -x[0])
            broker = {}
            cash = None
            if self.mode != "test":
                broker = self.c.positions()
                cash = float(((self.c.summary() or {}).get("cash") or {}).get("availableToTrade", 0))
            for strength, t, ysym, candles, meta in candidates:
                if slots <= 0 or free < 5:
                    break
                if t in broker:
                    self.detail(f"{t}: sygnał, ale masz tę spółkę poza botem – pomijam")
                    continue
                value = min(per_trade, free)
                if cash is not None:
                    value = min(value, cash * 0.97)
                price = candles[-1]["c"]
                try:
                    fx = self.src.fx(meta.get("currency"), self.account.get("currency"))
                except Exception as e:  # noqa: BLE001
                    self.detail(f"{t}: brak kursu waluty – {e}")
                    continue
                price_acc = price * fx
                qty = floor_qty(value / price_acc, self.cfg.get("qty_decimals", 4))
                if qty <= 0 or qty * price_acc < 1:
                    self.detail(f"{t}: za mało środków na zakup")
                    continue
                if self.mode != "test":
                    try:
                        self.c.market_order(t, qty)
                    except T212Error as e:
                        whole = math.floor(qty)
                        if whole >= 1 and whole != qty:
                            try:
                                self.c.market_order(t, whole)
                                qty = whole
                            except T212Error as e2:
                                self.detail(f"{t}: zlecenie odrzucone – {e2}")
                                continue
                        else:
                            self.detail(f"{t}: zlecenie odrzucone – {e}")
                            continue
                cost = qty * price_acc
                name = t.replace("_US_EQ", "").replace("_EQ", "")
                with self.lock:
                    self.state["positions"][t] = {
                        "qty": qty, "entry": price, "high": price, "last": price, "cost": cost,
                        "name": name, "synced": self.mode == "test",
                        "opened": datetime.now().strftime("%Y-%m-%d %H:%M")}
                free -= cost
                if cash is not None:
                    cash -= cost
                slots -= 1
                bought += 1
                cur = self.account.get("currency") or ""
                self.event("buy", f"Kupiłem {name}: {qty:g} szt. za {cost:.2f} {cur}")
                self.save()
        if not bought:
            if checked and closed == checked:
                self.event("wait", "Czekamy – giełda zamknięta.")
            else:
                self.event("wait", f"Czekamy – brak okazji (sprawdzono {checked}).")
        self.save()

    # --- notowania na żywo i wartość portfela --------------------------------------
    def refresh_quotes(self):
        watch = [t for t in self.state["positions"]]
        for t, y in self.tickers()[:15]:
            if t not in watch:
                watch.append(t)
        ymap = dict(self.tickers())
        for t in watch:
            if self.stop_event.is_set():
                return
            try:
                q = self.src.quote(t, ymap.get(t, yahoo_symbol(t)))
            except Exception:  # noqa: BLE001
                continue
            with self.lock:
                old = self.quotes.get(t, {})
                old.update({k: v for k, v in q.items() if v is not None})
                self.quotes[t] = old

    def refresh_account(self):
        if self.mode == "test":
            unreal = sum(p["cost"] * (p.get("last", p["entry"]) / p["entry"] - 1)
                         for p in self.state["positions"].values())
            with self.lock:
                self.account.update({
                    "total": self.capital() + self.vault() + unreal,
                    "cash": self.capital() - self.invested()})
            return
        s = self.c.summary()
        try:
            self.portfolio = (list(self.c.positions().values()), s)
        except T212Error as e:
            self.detail(f"Portfel: {e}")
        with self.lock:
            self.account.update({"total": s.get("totalValue"),
                                 "cash": (s.get("cash") or {}).get("availableToTrade"),
                                 "currency": s.get("currency") or self.account.get("currency")})

    def _speed(self):
        return getattr(self.src, "speed", 1) if self.mode == "test" else 1

    def quote_loop(self):
        while not self.stop_event.is_set():
            try:
                self.refresh_quotes()
            except Exception as e:  # noqa: BLE001
                self.detail(f"Notowania: {e}")
            self.stop_event.wait(2 if self.mode == "test" else 20)

    # --- pętla główna --------------------------------------------------------------
    def run(self):
        names = {"test": "GIEŁDA TESTOWA", "demo": "KONTO DEMO", "live": "PRAWDZIWE PIENIĄDZE"}
        try:
            self.refresh_account()
        except T212Error as e:
            self.event("error", f"Nie mogę połączyć się z Trading 212: {e}")
            return
        prof = "agresywna" if self.cfg.get("profile") == "agresywna" else "ostrożna"
        self.event("info", f"Start – {names[self.mode]}, gra {prof}, kwota do gry "
                           f"{self.budget:.2f} {self.account.get('currency') or ''}.")
        threading.Thread(target=self.quote_loop, daemon=True).start()
        next_scan = next_acc = 0
        while not self.stop_event.is_set():
            speed = self._speed()
            try:
                self.manage_exits()
                if time.time() >= next_scan:
                    self.scan_entries()
                    next_scan = time.time() + self.s["scan_minutes"] * 60 / speed
                if time.time() >= next_acc:
                    self.refresh_account()
                    next_acc = time.time() + (3 if self.mode == "test" else 30)
            except T212Error as e:
                self.event("error", f"Trading 212: {e}")
            except Exception as e:  # noqa: BLE001
                self.event("error", f"Błąd: {e}")
            self.stop_event.wait(max(0.5, min(60.0, 450.0 / speed)))
        self.event("info", "Bot zatrzymany. Otwarte pozycje zostają na koncie.")

    def stop(self):
        self.stop_event.set()


# =============================================================================
# OKNO PROGRAMU
# =============================================================================
import tkinter as tk  # noqa: E402
from tkinter import messagebox, ttk  # noqa: E402

BG, PANEL, PANEL2, BORDER = "#000000", "#040b06", "#08170c", "#0f4d22"
TEXT, MUTED = "#d4ffdd", "#5fae74"
ACCENT, GREEN, RED, ORANGE, GOLD = "#00ff41", "#00ff41", "#ff4040", "#ffb000", "#e8ff3a"
FONT, MONO = "Segoe UI", "Consolas"
HFONT = "Consolas"  # nagłówki w stylu terminala
RAIN_CHARS = "ｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾅﾆﾇﾈﾉﾊﾋﾌﾍﾎﾏﾐﾑﾒﾓﾔﾕﾖﾗﾘﾙﾚﾛﾜﾝ0123456789Z:.=*+-<>|$€"
RAIN_COLORS = ["#e6ffe9", "#7dff9a", "#3cff6b", "#20e050", "#14b83e", "#0f9433",
               "#0b7328", "#08581f", "#064418", "#043312", "#02240c", "#011a08"]


class MatrixRain:
    """Animowany deszcz znaków (efekt Matrix) na kanwie Tk."""

    def __init__(self, canvas, size=12, density=0.8, dim=0, interval=70):
        self.cv, self.size, self.density, self.dim, self.interval = canvas, size, density, dim, interval
        self.cols, self.running, self.job = [], True, None
        self.font = (MONO, size)
        self.cw, self.ch = int(size * 0.95) + 2, size + 4
        canvas.bind("<Configure>", lambda e: self.build(), add="+")
        self.job = canvas.after(200, self.step)

    def color(self, i, n):
        k = min(len(RAIN_COLORS) - 1, int(i / max(1, n - 1) * (len(RAIN_COLORS) - 1)) + self.dim)
        return RAIN_COLORS[min(k, len(RAIN_COLORS) - 1)]

    def build(self):
        cv = self.cv
        cv.delete("rain")
        self.cols = []
        try:
            w, h = cv.winfo_width(), cv.winfo_height()
        except tk.TclError:
            return
        if w < 10 or h < 10:
            return
        for n, x in enumerate(range(self.cw // 2, w, self.cw)):
            if random.random() > self.density:
                continue
            length = random.randint(6, max(8, min(24, h // self.ch + 4)))
            y = random.uniform(-h, h)
            tag = f"rc{n}"
            items = [cv.create_text(x, y - i * self.ch, text=random.choice(RAIN_CHARS),
                                    fill=self.color(i, length), font=self.font, tags=("rain", tag))
                     for i in range(length)]
            self.cols.append({"tag": tag, "y": y, "len": length, "items": items,
                              "v": self.ch * random.uniform(0.35, 1.0)})
        cv.tag_lower("rain")

    def step(self):
        try:
            if self.running and self.cols:
                cv, h = self.cv, self.cv.winfo_height()
                for c in self.cols:
                    cv.move(c["tag"], 0, c["v"])
                    c["y"] += c["v"]
                    cv.itemconfigure(c["items"][0], text=random.choice(RAIN_CHARS))
                    if random.random() < 0.15:
                        cv.itemconfigure(random.choice(c["items"]), text=random.choice(RAIN_CHARS))
                    if c["y"] - c["len"] * self.ch > h:
                        back = c["y"] + random.uniform(0, h * 0.6)
                        cv.move(c["tag"], 0, -back)
                        c["y"] -= back
            self.job = self.cv.after(self.interval, self.step)
        except tk.TclError:
            pass
EV_STYLE = {"buy": ("KUPIŁEM", GREEN), "sell": ("SPRZEDAŁEM", GOLD), "loss": ("STRACIŁEM", RED),
            "wait": ("CZEKAMY", MUTED), "info": ("INFO", ACCENT), "error": ("BŁĄD", RED)}
MODES = (("test", "Giełda testowa"), ("demo", "Demo T212"), ("live", "Prawdziwe"))


def data_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    p = os.path.join(base, "T212AutoBot")
    os.makedirs(p, exist_ok=True)
    return p


CFG_PATH = os.path.join(data_dir(), "config.json")
STATE_PATH = os.path.join(data_dir(), "state.json")
LOG_PATH = os.path.join(data_dir(), "bot.log")
ETF_CACHE = os.path.join(data_dir(), "etf_lista.json")

DEFAULT_CFG = {
    "mode": "test", "profile": "ostrozna", "budget": 500.0, "vault": True,
    "api_key": "", "api_secret": "", "auth": "basic", "qty_decimals": 4,
    "tickers": US_STOCKS, "currency": "PLN",
    "sim_trend": "Wzrosty", "sim_volat": "Średnia", "sim_spikes": "Średnio",
    "sim_speed": "Bardzo szybko (60×)", "strategy": {}, "matrix_anim": True,
    "keys": {"demo": {"key": "", "secret": ""}, "live": {"key": "", "secret": ""}},
}


def load_cfg():
    cfg = json.loads(json.dumps(DEFAULT_CFG))
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    keys = cfg.setdefault("keys", {})
    if cfg.get("api_key") and not any((keys.get(e) or {}).get("key") for e in ("demo", "live")):
        keys[cfg.get("env") or "demo"] = {"key": cfg["api_key"], "secret": cfg.get("api_secret", "")}
    return cfg


def save_cfg(cfg):
    try:
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def money(v, cur=""):
    if v is None:
        return "—"
    s = f"{v:,.2f}".replace(",", " ")
    return f"{s} {cur}".strip()


def mkbtn(master, text, cmd, bg=PANEL2, fg=TEXT, bold=False, **kw):
    b = tk.Button(master, text=text, command=cmd, bg=bg, fg=fg, relief="flat", bd=0,
                  activebackground=bg, activeforeground=fg, cursor="hand2",
                  font=(FONT, 10, "bold" if bold else "normal"), padx=12, pady=7, **kw)
    return b


def mkentry(master, var, show=None):
    return tk.Entry(master, textvariable=var, show=show, bg="#080b10", fg=TEXT,
                    insertbackground=TEXT, relief="flat", font=(FONT, 10),
                    highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT)


def add_paste_menu(entry, var):
    """Prawy przycisk myszy: Wklej / Wyczyść (oprócz Ctrl+V)."""
    menu = tk.Menu(entry, tearoff=0, bg=PANEL, fg=TEXT, activebackground=ACCENT, activeforeground="#001a06")

    def paste():
        try:
            var.set("".join(entry.clipboard_get().split()))
        except tk.TclError:
            pass
    menu.add_command(label="Wklej", command=paste)
    menu.add_command(label="Wyczyść", command=lambda: var.set(""))
    entry.bind("<Button-3>", lambda e: menu.tk_popup(e.x_root, e.y_root))


class Card(tk.Frame):
    def __init__(self, master, title=None, **kw):
        super().__init__(master, bg=PANEL, highlightbackground=BORDER, highlightthickness=1,
                         padx=12, pady=10, **kw)
        if title:
            tk.Label(self, text="> " + title.upper(), bg=PANEL, fg=ACCENT,
                     font=(HFONT, 9, "bold")).pack(anchor="w", pady=(0, 6))


class Stat(tk.Frame):
    def __init__(self, master, label, color=TEXT):
        super().__init__(master, bg=PANEL, highlightbackground=BORDER, highlightthickness=1,
                         padx=14, pady=8)
        tk.Label(self, text=label.upper(), bg=PANEL, fg=MUTED, font=(HFONT, 8, "bold")).pack(anchor="w")
        self.v = tk.Label(self, text="—", bg=PANEL, fg=color, font=(HFONT, 17, "bold"))
        self.v.pack(anchor="w")
        self.color = color

    def set(self, text, color=None):
        self.v.config(text=text, fg=color or self.color)


class Toggle(tk.Frame):
    """Rząd przycisków-wyboru (jak zakładki)."""

    def __init__(self, master, var, options, command=None):
        super().__init__(master, bg=PANEL)
        self.var, self.btns, self.command = var, {}, command
        for i, (val, txt) in enumerate(options):
            b = tk.Button(self, text=txt, relief="flat", bd=0, cursor="hand2", font=(FONT, 10, "bold"),
                          padx=8, pady=7, command=lambda v=val: self.pick(v))
            b.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 4, 0))
            self.columnconfigure(i, weight=1)
            self.btns[val] = b
        self.paint()

    def pick(self, v):
        self.var.set(v)
        self.paint()
        if self.command:
            self.command()

    def paint(self):
        for v, b in self.btns.items():
            on = v == self.var.get()
            b.config(bg=ACCENT if on else PANEL2, fg="#001a06" if on else MUTED,
                     activebackground=ACCENT if on else PANEL2)


class Toast:
    """Krótkie okienko w rogu ekranu: Kupiłem / Sprzedałem / Straciłem."""
    active = []

    def __init__(self, root, title, text, color):
        try:
            w = tk.Toplevel(root)
            w.overrideredirect(True)
            w.attributes("-topmost", True)
            w.configure(bg=color)
            inner = tk.Frame(w, bg=PANEL, padx=16, pady=10)
            inner.pack(padx=(5, 0))
            tk.Label(inner, text=title, bg=PANEL, fg=color, font=(FONT, 12, "bold")).pack(anchor="w")
            tk.Label(inner, text=text, bg=PANEL, fg=TEXT, font=(FONT, 10), wraplength=320,
                     justify="left").pack(anchor="w")
            w.update_idletasks()
            n = len(Toast.active)
            x = root.winfo_screenwidth() - w.winfo_reqwidth() - 24
            y = root.winfo_screenheight() - 90 - (n + 1) * (w.winfo_reqheight() + 10)
            w.geometry(f"+{x}+{max(10, y)}")
            Toast.active.append(w)
            root.after(5000, lambda: self.close(w))
        except tk.TclError:
            pass

    @staticmethod
    def close(w):
        if w in Toast.active:
            Toast.active.remove(w)
        try:
            w.destroy()
        except tk.TclError:
            pass


class KeysDialog(tk.Toplevel):
    """Osobne klucze API dla konta DEMO i PRAWDZIWEGO."""

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("Klucze API Trading 212")
        self.configure(bg=BG, padx=14, pady=12)
        self.transient(app)
        self.resizable(False, False)
        tk.Label(self, text="> KLUCZE API", bg=BG, fg=ACCENT, font=(HFONT, 12, "bold")).pack(anchor="w")
        tk.Label(self, text="W aplikacji Trading 212: Ustawienia → API (Beta) → Wygeneruj klucz.\n"
                            "Konto demo i prawdziwe mają OSOBNE klucze. Zaznacz uprawnienia: konto, portfel, zlecenia.",
                 bg=BG, fg=MUTED, font=(FONT, 9), justify="left").pack(anchor="w", pady=(2, 10))
        self.vars = {}
        keys = app.cfg.get("keys", {})
        for env, title, col in (("demo", "KONTO DEMO", ORANGE), ("live", "KONTO PRAWDZIWE", RED)):
            card = Card(self)
            card.pack(fill="x", pady=(0, 10))
            tk.Label(card, text=title, bg=PANEL, fg=col, font=(HFONT, 11, "bold")).pack(anchor="w", pady=(0, 6))
            k = keys.get(env) or {}
            vk, vs = tk.StringVar(value=k.get("key", "")), tk.StringVar(value=k.get("secret", ""))
            self.vars[env] = (vk, vs)
            ents = []
            for label, var, show in (("Klucz API", vk, None), ("Sekret API", vs, "•")):
                tk.Label(card, text=label, bg=PANEL, fg=MUTED, font=(FONT, 9)).pack(anchor="w")
                row = tk.Frame(card, bg=PANEL)
                row.pack(fill="x", pady=(0, 6))
                ent = mkentry(row, var, show)
                ent.config(width=46)
                ent.pack(side="left", fill="x", expand=True, ipady=4)
                add_paste_menu(ent, var)
                ents.append(ent)
                mkbtn(row, "Wklej", lambda v=var: self.paste(v)).pack(side="left", padx=(4, 0))
            sec = ents[1]
            row = tk.Frame(card, bg=PANEL)
            row.pack(fill="x")
            mkbtn(row, "Pokaż sekret", lambda e=sec: e.config(show="" if e.cget("show") else "•")).pack(side="left")
            mkbtn(row, "Sprawdź", lambda en=env: self.check(en)).pack(side="left", padx=4)
            mkbtn(row, "Usuń", lambda en=env: (self.vars[en][0].set(""), self.vars[en][1].set(""))).pack(side="left")
            st = tk.Label(row, bg=PANEL, fg=MUTED, font=(FONT, 9))
            st.pack(side="left", padx=8)
            self.vars[env] += (st,)
        row = tk.Frame(self, bg=BG)
        row.pack(fill="x")
        mkbtn(row, "Anuluj", self.destroy).pack(side="right", padx=(6, 0))
        mkbtn(row, "Zapisz klucze", self.save, bg=ACCENT, fg="#001a06", bold=True).pack(side="right")

    def paste(self, var):
        try:
            var.set("".join(self.clipboard_get().split()))
        except tk.TclError:
            messagebox.showinfo(APP, "Schowek jest pusty.", parent=self)

    def check(self, env):
        vk, vs, st = self.vars[env]
        key, sec = vk.get().strip(), vs.get().strip()
        if not key:
            st.config(text="wklej klucz", fg=ORANGE)
            return
        st.config(text="sprawdzam…", fg=MUTED)

        def job():
            try:
                s = T212Client(key, sec, env, "basic" if sec else "legacy").summary()
                txt = (f"działa ✓  wartość {money(s.get('totalValue'), s.get('currency', ''))}", GREEN)
            except T212Error as e:
                txt = (f"nie działa: {str(e)[:60]}", RED)
            self.after(0, lambda: st.config(text=txt[0], fg=txt[1]))

        threading.Thread(target=job, daemon=True).start()

    def save(self):
        for env, (vk, vs, _) in self.vars.items():
            self.app.store_keys(env, vk.get(), vs.get())
        m = self.app.v_mode.get()
        if m in ("demo", "live"):
            k = self.app.cfg["keys"].get(m) or {}
            self.app.v_key.set(k.get("key", ""))
            self.app.v_sec.set(k.get("secret", ""))
        self.app.push("keys_ok", "Zapisano klucze API.")
        self.destroy()


class EtfPicker(tk.Toplevel):
    """Okno wyboru ETF: wyszukiwanie, zaznaczanie, dodanie do listy bota."""

    def __init__(self, app, items, current):
        super().__init__(app)
        self.app, self.items = app, items
        self.sel = {i["ticker"] for i in items if i["ticker"] in current}
        self.title(f"Wybór ETF – {len(items)} dostępnych w Trading 212")
        self.configure(bg=BG)
        self.geometry("820x600")
        self.transient(app)
        top = tk.Frame(self, bg=BG, padx=12, pady=10)
        top.pack(fill="x")
        tk.Label(top, text="> SZUKAJ", bg=BG, fg=ACCENT, font=(HFONT, 10, "bold")).pack(side="left")
        self.v_q = tk.StringVar()
        ent = mkentry(top, self.v_q)
        ent.pack(side="left", fill="x", expand=True, padx=8, ipady=4)
        ent.focus_set()
        self.v_q.trace_add("write", lambda *_: self.fill())
        self.v_cur = tk.StringVar(value="Wszystkie waluty")
        curs = ["Wszystkie waluty"] + sorted({i.get("currency") or "?" for i in items})
        cb = ttk.Combobox(top, textvariable=self.v_cur, values=curs, state="readonly", width=16)
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self.fill())

        mid = tk.Frame(self, bg=PANEL)
        mid.pack(fill="both", expand=True, padx=12)
        self.tv = ttk.Treeview(mid, columns=("x", "t", "n", "c"), show="headings", selectmode="none")
        for k, txt, w in (("x", "✓", 40), ("t", "Ticker", 120), ("n", "Nazwa", 520), ("c", "Waluta", 70)):
            self.tv.heading(k, text=txt)
            self.tv.column(k, width=w, anchor="center" if k == "x" else "w")
        self.tv.tag_configure("on", foreground=ACCENT, background="#06210e")
        sb = ttk.Scrollbar(mid, command=self.tv.yview)
        self.tv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tv.pack(fill="both", expand=True)
        self.tv.bind("<ButtonRelease-1>", self.toggle)

        bot = tk.Frame(self, bg=BG, padx=12, pady=10)
        bot.pack(fill="x")
        mkbtn(bot, "Zaznacz widoczne", lambda: self.mark(True)).pack(side="left")
        mkbtn(bot, "Odznacz widoczne", lambda: self.mark(False)).pack(side="left", padx=6)
        self.count = tk.Label(bot, bg=BG, fg=MUTED, font=(HFONT, 10))
        self.count.pack(side="left", padx=10)
        mkbtn(bot, "Zastąp listę bota", lambda: self.apply(False), bg=ACCENT, fg="#001a06",
              bold=True).pack(side="right")
        mkbtn(bot, "Dodaj do listy", lambda: self.apply(True)).pack(side="right", padx=6)
        self.fill()

    def visible(self):
        q = self.v_q.get().strip().lower()
        cur = self.v_cur.get()
        for i in self.items:
            if cur != "Wszystkie waluty" and (i.get("currency") or "?") != cur:
                continue
            if q and q not in i["ticker"].lower() and q not in (i.get("name") or "").lower():
                continue
            yield i

    def fill(self):
        self.tv.delete(*self.tv.get_children())
        for n, i in enumerate(self.visible()):
            if n >= 3000:
                break
            on = i["ticker"] in self.sel
            self.tv.insert("", "end", iid=i["ticker"], values=("✓" if on else "", i["ticker"],
                                                              i.get("name", ""), i.get("currency", "")),
                           tags=("on",) if on else ())
        self.count.config(text=f"Zaznaczone: {len(self.sel)}")

    def toggle(self, event):
        iid = self.tv.identify_row(event.y)
        if not iid:
            return
        if iid in self.sel:
            self.sel.discard(iid)
            self.tv.item(iid, values=("",) + tuple(self.tv.item(iid, "values"))[1:], tags=())
        else:
            self.sel.add(iid)
            self.tv.item(iid, values=("✓",) + tuple(self.tv.item(iid, "values"))[1:], tags=("on",))
        self.count.config(text=f"Zaznaczone: {len(self.sel)}")

    def mark(self, on):
        for i in self.visible():
            (self.sel.add if on else self.sel.discard)(i["ticker"])
        self.fill()

    def apply(self, add):
        chosen = [App._etf_line(i) for i in self.items if i["ticker"] in self.sel]
        if not chosen:
            messagebox.showinfo(APP, "Zaznacz przynajmniej jeden ETF (kliknij w wiersz).", parent=self)
            return
        lines = [ln for ln in self.app.t_tickers.get("1.0", "end").splitlines() if ln.strip()] if add else []
        have = {parse_ticker_line(ln)[0] for ln in lines if parse_ticker_line(ln)}
        lines += [ln for ln in chosen if parse_ticker_line(ln)[0] not in have]
        self.app._set_tickers(lines)
        self.app._event("info", f"Lista bota: {len(lines)} pozycji (wybrane ETF: {len(chosen)}).")
        self.destroy()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.cfg = load_cfg()
        self.engine = None
        self.thread = None
        self.running = False
        self.q = queue.Queue()
        self.last_wait_line = None
        self.title(f"{APP} {VERSION}")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(1320, sw - 40), min(820, sh - 90)
        self.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+10")
        self.minsize(900, 560)
        try:
            self.state("zoomed")
        except tk.TclError:
            pass
        self.configure(bg=BG)
        self._style()
        self._build()
        self.after(300, self._tick)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def _style(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure("Treeview", background="#080b10", fieldbackground="#080b10", foreground=TEXT,
                    rowheight=28, bordercolor=BORDER, borderwidth=0, font=(FONT, 10))
        s.configure("Treeview.Heading", background=PANEL2, foreground=MUTED, relief="flat",
                    font=(FONT, 9, "bold"))
        s.map("Treeview", background=[("selected", "#0b3d1a")], foreground=[("selected", ACCENT)])
        s.configure("TNotebook", background=BG, borderwidth=0)
        s.configure("TNotebook.Tab", background=PANEL2, foreground=MUTED, padding=(14, 7),
                    font=(FONT, 10, "bold"))
        s.map("TNotebook.Tab", background=[("selected", PANEL)], foreground=[("selected", ACCENT)])
        s.configure("Vertical.TScrollbar", background=PANEL2, troughcolor=BG, arrowcolor=ACCENT,
                    bordercolor=BG)
        s.configure("TCombobox", fieldbackground="#080b10", background=PANEL2, foreground=TEXT,
                    arrowcolor=TEXT)

    # ------------------------------------------------------------------------
    def _build(self):
        self.rains = []
        bgc = tk.Canvas(self, bg=BG, highlightthickness=0)
        bgc.place(x=0, y=0, relwidth=1, relheight=1)
        self.rains.append(MatrixRain(bgc, size=13, density=0.55, dim=2, interval=90))

        head = tk.Canvas(self, bg=BG, height=70, highlightthickness=0)
        head.pack(fill="x")
        self.rains.append(MatrixRain(head, size=12, density=0.9, dim=1, interval=60))
        head.create_rectangle(12, 12, 360, 58, fill=BG, outline=ACCENT, width=1, tags="ui")
        head.create_text(26, 35, anchor="w", text="TRADING212", fill=TEXT, font=(HFONT, 18, "bold"), tags="ui")
        head.create_text(178, 35, anchor="w", text="AUTOBOT", fill=ACCENT, font=(HFONT, 18, "bold"), tags="ui")
        head.create_text(300, 35, anchor="w", text=f"v{VERSION}", fill=MUTED, font=(HFONT, 9), tags="ui")
        top = tk.Frame(head, bg=BG, padx=10, pady=6, highlightthickness=1, highlightbackground=ACCENT)
        win = head.create_window(0, 35, anchor="e", window=top, tags="ui")
        head.bind("<Configure>", lambda e: (head.coords(win, e.width - 12, 35), head.tag_raise("ui")), add="+")
        self.b_stop = mkbtn(top, "■  STOP", self.stop, bg=RED, fg="white", bold=True, state="disabled")
        self.b_stop.pack(side="right", padx=(8, 0))
        self.b_start = mkbtn(top, "▶  START", self.start, bg=GREEN, fg="#001a06", bold=True)
        self.b_start.pack(side="right", padx=(14, 0))
        self.status = tk.Label(top, text="● zatrzymany", bg=BG, fg=MUTED, font=(HFONT, 10))
        self.status.pack(side="right")
        self.badge = tk.Label(top, bg=BG, font=(HFONT, 10, "bold"), padx=10)
        self.badge.pack(side="right", padx=6)
        tk.Frame(self, bg=ACCENT, height=1).pack(fill="x")

        stats = tk.Frame(self, bg=BG)
        stats.pack(fill="x", padx=14, pady=(12, 0))
        self.st_total = Stat(stats, "Wartość portfela")
        self.st_cash = Stat(stats, "Wolne dla bota")
        self.st_inv = Stat(stats, "W akcjach")
        self.st_today = Stat(stats, "Wynik dziś")
        self.st_vault = Stat(stats, "Skarbiec (zysk)", GOLD)
        for i, w in enumerate((self.st_total, self.st_cash, self.st_inv, self.st_today, self.st_vault)):
            w.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
            stats.columnconfigure(i, weight=1)

        ban = tk.Canvas(self, bg=BG, height=46, highlightthickness=1, highlightbackground=BORDER)
        ban.pack(fill="x", padx=14, pady=12)
        self.rains.append(MatrixRain(ban, size=10, density=0.7, dim=4, interval=80))
        self.ban_box = ban.create_rectangle(8, 8, 600, 38, fill=BG, outline="", tags="ui")
        self.ban_tag = ban.create_text(18, 23, anchor="w", text="CZEKAMY", fill=MUTED,
                                       font=(HFONT, 13, "bold"), tags="ui")
        self.ban_txt = ban.create_text(140, 23, anchor="w", text="Wybierz ustawienia i naciśnij START.",
                                       fill=TEXT, font=(FONT, 11), tags="ui")
        self.ban = ban
        ban.bind("<Configure>", lambda e: self._fit_banner(), add="+")

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self._build_left(body)
        self._build_right(body)
        self._mode_changed(save=False)

    def _build_left(self, body):
        holder = tk.Frame(body, bg=BG, width=330)
        holder.pack(side="left", fill="y")
        holder.pack_propagate(False)
        cv = tk.Canvas(holder, bg=BG, highlightthickness=0)
        sb = ttk.Scrollbar(holder, orient="vertical", command=cv.yview)
        cv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        cv.pack(side="left", fill="both", expand=True)
        left = tk.Frame(cv, bg=BG)
        win = cv.create_window((0, 0), window=left, anchor="nw")
        left.bind("<Configure>", lambda e: cv.configure(scrollregion=cv.bbox("all")))
        cv.bind("<Configure>", lambda e: cv.itemconfigure(win, width=e.width - 4))
        self.bind_all("<MouseWheel>", lambda e: cv.yview_scroll(int(-e.delta / 120), "units")
                      if str(e.widget).startswith(str(cv)) else None)

        c = Card(left, "Tryb gry")
        c.pack(fill="x", pady=(0, 8))
        self.v_profile = tk.StringVar(value=self.cfg["profile"])
        Toggle(c, self.v_profile, (("ostrozna", "Ostrożna"), ("agresywna", "Agresywna")),
               self._profile_changed).pack(fill="x")
        self.prof_info = tk.Label(c, bg=PANEL, fg=MUTED, font=(FONT, 9), justify="left", wraplength=290)
        self.prof_info.pack(anchor="w", pady=(6, 0))
        self.v_anim = tk.BooleanVar(value=self.cfg.get("matrix_anim", True))
        tk.Checkbutton(c, text="Animacja Matrix w tle", variable=self.v_anim, command=self._anim_changed,
                       bg=PANEL, fg=TEXT, selectcolor="#000000", activebackground=PANEL,
                       activeforeground=ACCENT, font=(FONT, 9)).pack(anchor="w", pady=(4, 0))
        for r in self.rains:
            r.running = self.v_anim.get()

        c = Card(left, "Kwota do gry")
        c.pack(fill="x", pady=(0, 8))
        self.v_budget = tk.StringVar(value=f"{self.cfg['budget']:g}")
        tk.Entry(c, textvariable=self.v_budget, bg="#080b10", fg=TEXT, insertbackground=TEXT, relief="flat",
                 font=(FONT, 18, "bold"), justify="right", highlightthickness=1,
                 highlightbackground=BORDER, highlightcolor=ACCENT).pack(fill="x", ipady=3)
        self.v_vault = tk.BooleanVar(value=self.cfg["vault"])
        tk.Checkbutton(c, text="Zysk odkładaj do skarbca (nie graj nim)", variable=self.v_vault,
                       bg=PANEL, fg=TEXT, selectcolor="#080b10", activebackground=PANEL,
                       activeforeground=TEXT, font=(FONT, 9)).pack(anchor="w", pady=(6, 0))

        c = Card(left, "Konto")
        c.pack(fill="x", pady=(0, 8))
        self.v_mode = tk.StringVar(value=self.cfg["mode"])
        Toggle(c, self.v_mode, MODES, self._mode_changed).pack(fill="x", pady=(0, 8))
        self.v_key = tk.StringVar(value=self.cfg["api_key"])
        self.v_sec = tk.StringVar(value=self.cfg["api_secret"])
        self.keys_lbl = tk.Label(c, bg=PANEL, fg=MUTED, font=(FONT, 9), justify="left")
        self.keys_lbl.pack(anchor="w", pady=(0, 4))
        self.sec_entry = None
        for label, var, show in (("Klucz API (API key)", self.v_key, None),
                                 ("Sekret API (API secret)", self.v_sec, "•")):
            tk.Label(c, text=label, bg=PANEL, fg=MUTED, font=(FONT, 9)).pack(anchor="w")
            row = tk.Frame(c, bg=PANEL)
            row.pack(fill="x", pady=(0, 6))
            ent = mkentry(row, var, show)
            ent.pack(side="left", fill="x", expand=True, ipady=4)
            add_paste_menu(ent, var)
            mkbtn(row, "Wklej", lambda v=var: self._paste(v)).pack(side="left", padx=(4, 0))
            if show:
                self.sec_entry = ent
                mkbtn(row, "Pokaż", self._toggle_secret).pack(side="left", padx=(4, 0))
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x")
        mkbtn(row, "Sprawdź połączenie", self.test_conn).pack(side="left", fill="x", expand=True)
        mkbtn(row, "Klucze demo / prawdziwe…", lambda: KeysDialog(self), bg=ACCENT, fg="#001a06",
              bold=True).pack(side="left", fill="x", expand=True, padx=(4, 0))

        self.sim_card = Card(left, "Giełda testowa – zachowanie rynku")
        self.sim_card.pack(fill="x", pady=(0, 8))
        self.sim_vars = {}
        for key, label, opts in (("sim_trend", "Trend", list(TREND)),
                                 ("sim_volat", "Zmienność cen", list(VOLAT)),
                                 ("sim_spikes", "Skoki wolumenu", list(SPIKES)),
                                 ("sim_speed", "Prędkość czasu", list(SPEED))):
            tk.Label(self.sim_card, text=label, bg=PANEL, fg=MUTED, font=(FONT, 9)).pack(anchor="w")
            v = tk.StringVar(value=self.cfg[key])
            cb = ttk.Combobox(self.sim_card, textvariable=v, values=opts, state="readonly")
            cb.pack(fill="x", pady=(0, 6))
            cb.bind("<<ComboboxSelected>>", lambda e: self._sim_changed())
            self.sim_vars[key] = v

        c = Card(left, "Spółki i ETF")
        c.pack(fill="x", pady=(0, 8))
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x", pady=(0, 6))
        mkbtn(row, "Akcje USA", self._load_us).pack(side="left", fill="x", expand=True)
        mkbtn(row, "Wszystkie ETF", self._load_etf).pack(side="left", fill="x", expand=True, padx=(4, 0))
        mkbtn(row, "Wybierz ETF…", self._pick_etf, bg=ACCENT, fg="#001a06", bold=True).pack(
            side="left", fill="x", expand=True, padx=(4, 0))
        self.t_tickers = tk.Text(c, height=7, bg="#080b10", fg=TEXT, insertbackground=TEXT,
                                 relief="flat", font=(MONO, 9), wrap="none")
        self.t_tickers.insert("1.0", "\n".join(self.cfg["tickers"]))
        self.t_tickers.pack(fill="x")
        self.tick_info = tk.Label(c, bg=PANEL, fg=MUTED, font=(FONT, 8), justify="left")
        self.tick_info.pack(anchor="w", pady=(4, 0))
        self._count_tickers()
        self.t_tickers.bind("<KeyRelease>", lambda e: self._count_tickers())

    def _build_right(self, body):
        right = tk.Frame(body, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=(12, 0))
        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True)

        def tree(parent, cols, height=None):
            fr = tk.Frame(parent, bg=PANEL)
            t = ttk.Treeview(fr, columns=[c[0] for c in cols], show="headings")
            for k, txt, w in cols:
                t.heading(k, text=txt)
                t.column(k, width=w, anchor="w")
            sb = ttk.Scrollbar(fr, command=t.yview)
            t.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            t.pack(fill="both", expand=True)
            for tag, col in (("up", GREEN), ("down", RED), ("hot", GOLD), ("mine", ACCENT)):
                t.tag_configure(tag, foreground=col)
            return fr, t

        fr, self.live = tree(nb, (("t", "Spółka / ETF", 150), ("p", "Cena", 100), ("c", "Zmiana dziś", 100),
                                  ("v", "Wolumen", 90), ("s", "Ocena bota", 300)))
        nb.add(fr, text="Na żywo")
        fr, self.pos = tree(nb, (("t", "Spółka", 140), ("q", "Ilość", 80), ("e", "Cena kupna", 100),
                                 ("l", "Teraz", 100), ("p", "Wynik", 110), ("o", "Kupiona", 140)))
        nb.add(fr, text="Pozycje bota")

        pf = tk.Frame(nb, bg=PANEL)
        bar = tk.Frame(pf, bg=PANEL, padx=8, pady=6)
        bar.pack(fill="x")
        mkbtn(bar, "Odczytaj portfel", self._read_portfolio, bg=ACCENT, fg="#001a06", bold=True).pack(side="left")
        self.port_info = tk.Label(bar, text="Wszystkie akcje i ETF na Twoim koncie Trading 212.",
                                  bg=PANEL, fg=MUTED, font=(FONT, 9), justify="left", wraplength=700)
        self.port_info.pack(side="left", padx=10)
        fr2, self.port = tree(pf, (("n", "Nazwa", 220), ("t", "Ticker", 110), ("q", "Ilość", 80),
                                   ("a", "Śr. cena", 90), ("c", "Teraz", 90), ("v", "Wartość", 120),
                                   ("p", "Wynik", 90), ("w", "Kto kupił", 80)))
        fr2.pack(fill="both", expand=True)
        nb.add(pf, text="Portfel")

        evf = tk.Frame(nb, bg=PANEL)
        self.ev = tk.Text(evf, bg="#080b10", fg=TEXT, font=(FONT, 11), relief="flat", wrap="word",
                          state="disabled", padx=10, pady=8)
        sb = ttk.Scrollbar(evf, command=self.ev.yview)
        self.ev.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.ev.pack(fill="both", expand=True)
        for kind, (_, col) in EV_STYLE.items():
            self.ev.tag_configure(kind, foreground=col, font=(HFONT, 11, "bold"))
        self.ev.tag_configure("time", foreground=MUTED)
        nb.add(evf, text="Zdarzenia")

        fr, self.hist = tree(nb, (("czas", "Czas", 130), ("ticker", "Spółka", 120), ("kupno", "Kupno", 90),
                                  ("sprzedaz", "Sprzedaż", 90), ("ilosc", "Ilość", 70),
                                  ("wynik", "Wynik", 90), ("powod", "Powód", 320)))
        nb.add(fr, text="Historia")

        df = tk.Frame(nb, bg=PANEL)
        self.det = tk.Text(df, bg="#080b10", fg=MUTED, font=(MONO, 9), relief="flat", wrap="word",
                           state="disabled")
        sb = ttk.Scrollbar(df, command=self.det.yview)
        self.det.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.det.pack(fill="both", expand=True)
        nb.add(df, text="Szczegóły")
        self.nb = nb
        nb.select(3)

    # ------------------------------------------------------------------------
    def _paste(self, var):
        try:
            var.set("".join(self.clipboard_get().split()))
        except tk.TclError:
            messagebox.showinfo(APP, "Schowek jest pusty – skopiuj klucz w aplikacji Trading 212.")

    def _profile_changed(self):
        p = PROFILES[self.v_profile.get()]
        if self.v_profile.get() == "agresywna":
            txt = (f"Częstsze i szybsze transakcje: skan co {p['scan_minutes']} min, do {p['max_positions']} "
                   f"pozycji, sprzedaż {p['trail_pct']}% od szczytu, stop {p['stop_loss_pct']}%, cel "
                   f"+{p['take_profit_pct']}%. Większe ryzyko strat.")
        else:
            txt = (f"Spokojniej: skan co {p['scan_minutes']} min, do {p['max_positions']} pozycji, "
                   f"sprzedaż {p['trail_pct']}% od szczytu, stop {p['stop_loss_pct']}%, cel +{p['take_profit_pct']}%.")
        self.prof_info.config(text=txt)

    def _mode_changed(self, save=True):
        m = self.v_mode.get()
        names = {"test": ("GIEŁDA TESTOWA", ACCENT), "demo": ("KONTO DEMO", ORANGE),
                 "live": ("PRAWDZIWE PIENIĄDZE", RED)}
        self.badge.config(text=names[m][0], fg=names[m][1])
        state = "readonly" if m == "test" else "disabled"
        for w in self.sim_card.winfo_children():
            if isinstance(w, ttk.Combobox):
                w.config(state=state)
        self._profile_changed()
        if m in ("demo", "live"):
            k = self.cfg.setdefault("keys", {}).get(m) or {}
            if k.get("key"):
                self.v_key.set(k["key"])
                self.v_sec.set(k.get("secret", ""))
        self._keys_info()

    def _keys_info(self):
        keys = self.cfg.get("keys", {})
        stat = lambda e: "zapisany ✓" if (keys.get(e) or {}).get("key") else "brak"  # noqa: E731
        self.keys_lbl.config(text=f"Klucz DEMO: {stat('demo')}   ·   Klucz PRAWDZIWY: {stat('live')}")

    def store_keys(self, env, key, secret):
        self.cfg.setdefault("keys", {})[env] = {"key": "".join(key.split()), "secret": "".join(secret.split())}
        save_cfg(self.cfg)
        self._keys_info()

    def _toggle_secret(self):
        if self.sec_entry is not None:
            self.sec_entry.config(show="" if self.sec_entry.cget("show") else "•")

    def _sim_changed(self):
        for k, v in self.sim_vars.items():
            self.cfg[k] = v.get()
        save_cfg(self.cfg)
        if self.engine and isinstance(self.engine.src, MarketSim):
            self.engine.src.set(self.cfg["sim_trend"], self.cfg["sim_volat"],
                                self.cfg["sim_spikes"], self.cfg["sim_speed"])
            self.push("info", "Zmieniono zachowanie giełdy testowej.")

    def _count_tickers(self):
        n = sum(1 for line in self.t_tickers.get("1.0", "end").splitlines() if parse_ticker_line(line))
        self.tick_info.config(text=f"{n} na liście. Bot sprawdza je po kolei, partiami.\n"
                                   "Format: AAPL_US_EQ lub TICKER_T212=SYMBOL_YAHOO")

    def _set_tickers(self, lines):
        self.t_tickers.delete("1.0", "end")
        self.t_tickers.insert("1.0", "\n".join(lines))
        self._count_tickers()

    def _load_us(self):
        self._set_tickers(US_STOCKS)

    @staticmethod
    def _etf_line(i):
        return f"{i['ticker']}   # {(i.get('name') or '')[:34]}"

    def _load_etf(self):
        self._get_etf("all")

    def _pick_etf(self):
        self._get_etf("pick")

    def _client_from_keys(self):
        """Klient Trading 212 z wklejonych kluczy (wykrywa demo/prawdziwe)."""
        key, sec = self.v_key.get().strip(), self.v_sec.get().strip()
        mode = self.v_mode.get()
        env = mode if mode in ("demo", "live") else self.cfg.get("env")
        auth = self.cfg.get("auth", "basic")
        if not env:
            env, auth, _ = detect_connection(key, sec, lambda m: self.q.put(("detail", m)))
            if not env:
                raise T212Error("klucz API nie działa – kliknij „Sprawdź połączenie”")
            self.cfg["env"], self.cfg["auth"] = env, auth
            save_cfg(self.cfg)
        return T212Client(key, sec, env, auth)

    def _get_etf(self, action):
        try:
            with open(ETF_CACHE, encoding="utf-8") as f:
                cache = json.load(f)
            if cache.get("day") == str(date.today()) and cache.get("items"):
                self.q.put(("etf_items", (cache["items"], action)))
                return
        except (OSError, ValueError):
            pass
        if not self.v_key.get().strip():
            messagebox.showinfo(APP, "Do pobrania listy ETF wklej klucz API (z konta demo lub prawdziwego).")
            return
        self.push("info", "Pobieram listę wszystkich ETF z Trading 212 (może to potrwać do minuty)…")

        def job():
            try:
                inst = self._client_from_keys().instruments()
            except T212Error as e:
                self.q.put(("error", f"Nie udało się pobrać ETF: {e}"))
                return
            items = sorted(({"ticker": i.get("ticker", ""), "name": i.get("shortName") and
                             f"{i.get('shortName')} – {i.get('name', '')}" or i.get("name", ""),
                             "currency": i.get("currencyCode", "")}
                            for i in inst if i.get("type") == "ETF" and i.get("ticker")),
                           key=lambda i: i["ticker"])
            try:
                with open(ETF_CACHE, "w", encoding="utf-8") as f:
                    json.dump({"day": str(date.today()), "items": items}, f, ensure_ascii=False)
            except OSError:
                pass
            self.q.put(("etf_items", (items, action)))

        threading.Thread(target=job, daemon=True).start()

    def _etf_ready(self, items, action):
        if action == "all":
            self._set_tickers([self._etf_line(i) for i in items])
            self._event("info", f"Wczytano wszystkie ETF z Trading 212: {len(items)}.")
        else:
            current = {parse_ticker_line(ln)[0] for ln in
                       self.t_tickers.get("1.0", "end").splitlines() if parse_ticker_line(ln)}
            EtfPicker(self, items, current)

    # --- portfel (wszystkie kupione akcje na koncie) ---------------------------
    def _read_portfolio(self):
        if self.v_mode.get() == "test" and not (self.engine and self.engine.mode != "test"):
            self._show_portfolio(None)
            return
        if not self.v_key.get().strip():
            messagebox.showinfo(APP, "Wklej klucz API, żeby odczytać portfel z Trading 212.")
            return
        self.port_info.config(text="Odczytuję portfel z Trading 212…")

        def job():
            try:
                c = self._client_from_keys()
                pos = list(c.positions().values())
                s = c.summary()
                self.q.put(("portfolio", (pos, s)))
            except T212Error as e:
                self.q.put(("error", f"Nie udało się odczytać portfela: {e}"))

        threading.Thread(target=job, daemon=True).start()

    def _show_portfolio(self, data):
        self.port.delete(*self.port.get_children())
        bot = set(self.engine.state["positions"]) if self.engine else set()
        if data is None:  # giełda testowa – tylko pozycje bota
            if not self.engine:
                self.port_info.config(text="Giełda testowa: portfel pojawi się po starcie bota.")
                return
            st, _, acc = self.engine.snapshot()
            cur = acc.get("currency") or ""
            total_pl = 0.0
            for t, p in st["positions"].items():
                last = p.get("last", p["entry"])
                val = p["cost"] * last / p["entry"]
                pl = val - p["cost"]
                total_pl += pl
                self.port.insert("", "end", values=(p.get("name", t), t, f"{p['qty']:g}", f"{p['entry']:.2f}",
                                                    f"{last:.2f}", money(val, cur), f"{pl:+.2f}", "BOT"),
                                 tags=("up" if pl >= 0 else "down",))
            self.port_info.config(text=f"Giełda testowa · pozycje: {len(st['positions'])} · "
                                       f"wynik otwartych: {total_pl:+.2f} {cur}")
            return
        pos, summ = data
        cur = summ.get("currency", "")
        rows = []
        for p in pos:
            ins = p.get("instrument") or {}
            t = ins.get("ticker") or p.get("ticker", "")
            w = p.get("walletImpact") or {}
            val = w.get("currentValue")
            pl = w.get("unrealizedProfitLoss")
            rows.append((-(val or 0), ins.get("name") or t, t, p.get("quantity"), p.get("averagePricePaid"),
                         p.get("currentPrice"), val, pl, "BOT" if t in bot else "Ty"))
        rows.sort()
        for _, name, t, q, avg, now, val, pl, who in rows:
            self.port.insert("", "end", values=(
                (name or "")[:40], t, f"{q:g}" if q is not None else "—",
                f"{avg:.2f}" if avg else "—", f"{now:.2f}" if now else "—",
                money(val, cur), f"{pl:+.2f}" if pl is not None else "—", who),
                tags=("mine" if who == "BOT" else "up" if (pl or 0) >= 0 else "down",))
        inv = summ.get("investments") or {}
        self.port_info.config(text=(
            f"Wartość konta: {money(summ.get('totalValue'), cur)} · w akcjach: "
            f"{money(inv.get('currentValue'), cur)} · wolne: "
            f"{money((summ.get('cash') or {}).get('availableToTrade'), cur)} · wynik otwartych: "
            f"{(inv.get('unrealizedProfitLoss') or 0):+.2f} {cur} · pozycji: {len(rows)} · "
            f"odczyt {datetime.now():%H:%M:%S}"))

    # ------------------------------------------------------------------------
    def collect(self):
        try:
            budget = float(self.v_budget.get().replace(",", ".").replace(" ", ""))
        except ValueError:
            raise ValueError("Wpisz poprawną kwotę do gry, np. 500")
        if budget < 10:
            raise ValueError("Kwota do gry musi wynosić co najmniej 10.")
        self.cfg.update({
            "budget": budget, "vault": self.v_vault.get(), "profile": self.v_profile.get(),
            "mode": self.v_mode.get(), "api_key": self.v_key.get().strip(),
            "api_secret": self.v_sec.get().strip(),
            "tickers": [ln for ln in self.t_tickers.get("1.0", "end").splitlines() if ln.strip()],
        })
        for k, v in self.sim_vars.items():
            self.cfg[k] = v.get()
        if self.cfg["mode"] in ("demo", "live") and self.cfg["api_key"]:
            self.cfg.setdefault("keys", {})[self.cfg["mode"]] = {
                "key": self.cfg["api_key"], "secret": self.cfg["api_secret"]}
        save_cfg(self.cfg)
        return self.cfg

    def push(self, kind, text):
        self.q.put((kind, text))

    def test_conn(self):
        try:
            cfg = self.collect()
        except ValueError as e:
            messagebox.showwarning(APP, str(e))
            return
        if not cfg["api_key"]:
            messagebox.showwarning(APP, "Wklej klucz API (i sekret) z aplikacji Trading 212.")
            return
        self.push("info", "Sprawdzam klucz na koncie demo i prawdziwym…")

        def job():
            env, auth, s = detect_connection(cfg["api_key"], cfg["api_secret"],
                                             lambda m: self.q.put(("detail", m)))
            if not env:
                self.q.put(("error", "Klucz nie działa. Sprawdź: klucz z DEMO działa tylko na demo, "
                                     "konto Invest/ISA, uprawnienia klucza, brak blokady IP. "
                                     "Szczegóły w zakładce „Szczegóły”."))
                return
            cash = (s.get("cash") or {}).get("availableToTrade")
            cfg["env"], cfg["auth"] = env, auth
            cfg.setdefault("keys", {})[env] = {"key": cfg["api_key"], "secret": cfg["api_secret"]}
            save_cfg(cfg)
            self.q.put(("conn", (env, s.get("totalValue"), cash, s.get("currency", ""))))

        threading.Thread(target=job, daemon=True).start()

    def start(self):
        try:
            cfg = self.collect()
        except ValueError as e:
            messagebox.showwarning(APP, str(e))
            return
        client = None
        if cfg["mode"] != "test":
            if not cfg["api_key"]:
                messagebox.showwarning(APP, "Wklej klucz i sekret API albo wybierz „Giełda testowa”.")
                return
            if cfg["mode"] == "live" and not messagebox.askyesno(
                    APP, f"Bot będzie grał PRAWDZIWYMI pieniędzmi (do {cfg['budget']:g}).\n"
                         f"Tryb: {'AGRESYWNY' if cfg['profile'] == 'agresywna' else 'ostrożny'}.\n\n"
                         "Automatyczny handel może przynieść straty. Kontynuować?", icon="warning"):
                return
            k = cfg.get("keys", {}).get(cfg["mode"]) or {}
            key, sec = k.get("key") or cfg["api_key"], k.get("secret") or cfg["api_secret"]
            client = T212Client(key, sec, cfg["mode"], "basic" if sec else "legacy")
            src = YahooSource()
        else:
            src = MarketSim(cfg["sim_trend"], cfg["sim_volat"], cfg["sim_spikes"], cfg["sim_speed"])
        state_path = STATE_PATH.replace(".json", f"_{cfg['mode']}.json")
        self.engine = BotEngine(cfg, state_path, lambda k, t: self.q.put((k, t)),
                                lambda t: self.q.put(("detail", t)), client=client, source=src)
        self.thread = threading.Thread(target=self.engine.run, daemon=True)
        self.thread.start()
        self.running = True
        self.b_start.config(state="disabled")
        self.b_stop.config(state="normal")
        self.status.config(text="● gra", fg=GREEN)

    def stop(self):
        if self.engine:
            self.engine.stop()
        self.running = False
        self.b_start.config(state="normal")
        self.b_stop.config(state="disabled")
        self.status.config(text="● zatrzymany", fg=MUTED)

    # ------------------------------------------------------------------------
    def _event(self, kind, text):
        title, col = EV_STYLE.get(kind, ("INFO", ACCENT))
        now = datetime.now().strftime("%H:%M:%S")
        self.ban.itemconfigure(self.ban_tag, text=title, fill=col)
        self.ban.itemconfigure(self.ban_txt, text=text)
        self._fit_banner()
        self.ev.config(state="normal")
        if kind == "wait" and self.last_wait_line:
            self.ev.delete(self.last_wait_line, f"{self.last_wait_line} lineend+1c")
        else:
            self.last_wait_line = None
        start = self.ev.index("end-1c")
        self.ev.insert("end", f"[{now}] ", "time")
        self.ev.insert("end", f"> {title}  ", kind)
        self.ev.insert("end", text + "\n")
        if kind == "wait":
            self.last_wait_line = start
        self.ev.see("end")
        self.ev.config(state="disabled")
        if kind in ("buy", "sell", "loss"):
            Toast(self, title, text, col)
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(f"{datetime.now():%Y-%m-%d} {now} {title}: {text}\n")
        except OSError:
            pass

    def _fit_banner(self):
        try:
            box = self.ban.bbox(self.ban_txt)
            if box:
                self.ban.coords(self.ban_box, 8, 6, box[2] + 14, 40)
            self.ban.tag_raise("ui")
        except (tk.TclError, TypeError):
            pass

    def _anim_changed(self):
        on = self.v_anim.get()
        self.cfg["matrix_anim"] = on
        save_cfg(self.cfg)
        for r in self.rains:
            r.running = on

    def _detail(self, text):
        self.det.config(state="normal")
        self.det.insert("end", f"{datetime.now():%H:%M:%S}  {text}\n")
        if int(self.det.index("end-1c").split(".")[0]) > 3000:
            self.det.delete("1.0", "500.0")
        self.det.see("end")
        self.det.config(state="disabled")

    def _tick(self):
        try:
            for _ in range(200):
                kind, payload = self.q.get_nowait()
                if kind == "detail":
                    self._detail(payload)
                elif kind == "etf_items":
                    self._etf_ready(*payload)
                elif kind == "portfolio":
                    self._show_portfolio(payload)
                elif kind == "keys_ok":
                    self._keys_info()
                    self._event("info", payload)
                elif kind == "conn":
                    env, total, cash, cur = payload
                    self._event("info", f"Połączono: konto {'PRAWDZIWE' if env == 'live' else 'DEMO'}, "
                                        f"wartość {money(total, cur)}, wolne {money(cash, cur)}.")
                    self.st_total.set(money(total, cur))
                    self.v_mode.set(env)
                    for w in self.v_mode_toggle():
                        w.paint()
                    self._mode_changed()
                else:
                    self._event(kind, payload)
        except queue.Empty:
            pass
        self.refresh_view()
        if self.engine and self.thread and not self.thread.is_alive() and self.running:
            self.stop()
        self.after(1000, self._tick)

    def v_mode_toggle(self):
        out = []

        def walk(w):
            for ch in w.winfo_children():
                if isinstance(ch, Toggle) and ch.var is self.v_mode:
                    out.append(ch)
                walk(ch)
        walk(self)
        return out

    def refresh_view(self):
        if not self.engine:
            return
        try:
            st, quotes, acc = self.engine.snapshot()
        except (RuntimeError, ValueError):
            return
        cur = acc.get("currency") or ""
        e = self.engine
        inv = sum(p["cost"] for p in st["positions"].values())
        cap = e.budget + st["losses_total"] + (0 if e.vault_on() else st["profits_total"])
        self.st_total.set(money(acc.get("total"), cur))
        self.st_cash.set(money(max(0.0, cap - inv), cur))
        self.st_inv.set(money(inv, cur))
        today = st["realized_today"]
        self.st_today.set(("+" if today > 0 else "") + money(today, cur),
                          GREEN if today > 0 else RED if today < 0 else TEXT)
        self.st_vault.set(money(st["profits_total"] if e.vault_on() else 0.0, cur))

        self.pos.delete(*self.pos.get_children())
        for t, p in st["positions"].items():
            last = p.get("last", p["entry"])
            pnl = p["cost"] * (last / p["entry"] - 1)
            pct = (last / p["entry"] - 1) * 100
            self.pos.insert("", "end", values=(p.get("name", t), f"{p['qty']:g}", f"{p['entry']:.2f}",
                                               f"{last:.2f}", f"{pnl:+.2f} ({pct:+.1f}%)", p.get("opened", "")),
                            tags=("up" if pnl >= 0 else "down",))

        self.live.delete(*self.live.get_children())
        rows = []
        for t, qd in quotes.items():
            if qd.get("price") is None:
                continue
            mine = t in st["positions"]
            rows.append((0 if mine else 1, -(qd.get("vol") or 0), t, qd, mine))
        rows.sort(key=lambda r: (r[0], r[1]))
        for _, _, t, qd, mine in rows[:200]:
            chg = qd.get("chg")
            sig = "W PORTFELU" if mine else (qd.get("signal") or "")
            tag = "mine" if mine else "hot" if sig == "KUPUJ" else ("up" if (chg or 0) >= 0 else "down")
            name = t.replace("_US_EQ", "").replace("_EQ", "")
            self.live.insert("", "end", values=(
                name, f"{qd['price']:.2f} {qd.get('currency') or ''}".strip(),
                f"{chg:+.2f}%" if chg is not None else "—",
                f"{qd['vol']:.1f}×" if qd.get("vol") else "—", sig), tags=(tag,))

        pf = getattr(e, "portfolio", None)
        if pf is not None and pf is not getattr(self, "_pf_shown", None):
            self._pf_shown = pf
            self._show_portfolio(pf)
        elif e.mode == "test" and int(time.time()) % 3 == 0:
            self._show_portfolio(None)

        trades = st["trades"]
        if len(self.hist.get_children()) != len(trades):
            self.hist.delete(*self.hist.get_children())
            for tr in reversed(trades):
                self.hist.insert("", "end", values=[tr.get(k, "") for k in
                                                    ("czas", "ticker", "kupno", "sprzedaz", "ilosc", "wynik", "powod")],
                                 tags=("up" if tr.get("wynik", 0) >= 0 else "down",))

    def on_close(self):
        if self.engine and self.thread and self.thread.is_alive():
            if not messagebox.askyesno(APP, "Bot gra. Zatrzymać i zamknąć?\nOtwarte pozycje zostaną na koncie."):
                return
            self.engine.stop()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
