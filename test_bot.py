"""Testy AutoBota bez internetu (giełda testowa i sztuczny broker)."""
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader("autobot", os.path.join(HERE, "AutoBot.pyw"))
spec = importlib.util.spec_from_loader("autobot", loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)


class FakeBroker:
    def __init__(self, sim):
        self.sim, self.pos, self.orders = sim, {}, []

    def positions(self):
        out = {}
        for t, q in self.pos.items():
            price = self.sim.chart(t)[1]["price"]
            out[t] = {"currentPrice": price, "quantity": q, "quantityAvailableForTrading": q,
                      "averagePricePaid": self.avg[t]}
        return out

    def summary(self):
        return {"cash": {"availableToTrade": 100000}, "totalValue": 100000, "currency": "PLN"}

    def market_order(self, t, q):
        self.orders.append((t, q))
        if not hasattr(self, "avg"):
            self.avg = {}
        if q > 0:
            self.avg[t] = self.sim.chart(t)[1]["price"]
        self.pos[t] = round(self.pos.get(t, 0) + q, 6)
        if self.pos[t] <= 0:
            del self.pos[t]


def run_for(engine, seconds):
    th = threading.Thread(target=engine.run, daemon=True)
    th.start()
    time.sleep(seconds)
    engine.stop()
    th.join(10)


def main():
    assert m.yahoo_symbol("AAPL_US_EQ") == "AAPL"
    assert m.yahoo_symbol("VUSAl_EQ") == "VUSA.L"
    assert m.yahoo_symbol("EXSAd_EQ") == "EXSA.DE"
    assert m.parse_ticker_line("VUSAl_EQ   # Vanguard") == ("VUSAl_EQ", "VUSA.L")
    assert m.exit_signal({"entry": 100, "high": 100}, 96)[0]
    assert m.exit_signal({"entry": 100, "high": 105}, 102.3)[0]
    assert not m.exit_signal({"entry": 100, "high": 101}, 100.8)[0]
    assert m.YahooSource().fx("PLN", "PLN") == 1.0

    # 1) giełda testowa – tryb agresywny, zysk do skarbca
    events = []
    sim = m.MarketSim("Mocne wzrosty", "Średnia", "Często", 3000, seed=7)
    cfg = {"mode": "test", "profile": "agresywna", "budget": 1000, "vault": True,
           "tickers": m.US_STOCKS, "currency": "PLN"}
    e = m.BotEngine(cfg, os.path.join(tempfile.mkdtemp(), "s.json"),
                    lambda k, t: events.append((k, t)), source=sim)
    run_for(e, 20)
    kinds = [k for k, _ in events]
    assert "buy" in kinds, events
    assert "wait" in kinds
    assert e.invested() <= e.capital() + 1e-6
    if e.state["profits_total"] > 0:
        assert e.vault() == e.state["profits_total"]
        assert abs(e.capital() - (1000 + e.state["losses_total"])) < 1e-6
    print("Gielda testowa:", {k: kinds.count(k) for k in set(kinds)},
          "skarbiec", round(e.vault(), 2))

    # 2) konto (sztuczny broker) – zlecenia kupna i sprzedaży
    events.clear()
    sim2 = m.MarketSim("Mocne spadki", "Wysoka", "Często", 3000, seed=3)
    broker = FakeBroker(sim2)
    cfg2 = {"mode": "demo", "profile": "agresywna", "budget": 500, "vault": True,
            "tickers": m.US_STOCKS}
    e2 = m.BotEngine(cfg2, os.path.join(tempfile.mkdtemp(), "s.json"),
                     lambda k, t: events.append((k, t)), client=broker, source=sim2)
    run_for(e2, 20)
    buys = [o for o in broker.orders if o[1] > 0]
    sells = [o for o in broker.orders if o[1] < 0]
    assert buys, events
    assert set(e2.state["positions"]) == set(broker.pos), (e2.state["positions"], broker.pos)
    print("Konto:", len(buys), "kupna,", len(sells), "sprzedazy, straty",
          round(e2.state["losses_total"], 2))
    print("OK - testy przeszly")


if __name__ == "__main__":
    main()
