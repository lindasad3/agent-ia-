"""Spécifications des instruments et calcul de la valeur monétaire d'un mouvement de prix."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


@dataclass(frozen=True)
class SymbolSpec:
    name: str
    base: str
    quote: str
    pip_size: float
    digits: int
    contract_size: float
    min_lot: float = 0.01
    lot_step: float = 0.01
    max_lot: float = 50.0
    typical_spread_pips: float = 1.0
    commission_per_lot: float = 7.0  # aller-retour, devise du compte
    asset: str = "fx"                # fx | metal | index | stock

    def pips(self, price_distance: float) -> float:
        return price_distance / self.pip_size

    def round_price(self, price: float) -> float:
        return round(price, self.digits)


_SPREADS = {"EURUSD": 0.8, "GBPUSD": 1.2, "USDJPY": 1.0, "AUDUSD": 1.0, "USDCAD": 1.4, "USDCHF": 1.4,
            "EURJPY": 1.6, "GBPJPY": 2.2, "NZDUSD": 1.4, "EURGBP": 1.2, "XAUUSD": 2.5, "XAGUSD": 3.0}


# Indices (CFD) : 1 pip = 1 point d'indice ; frais = spread seul (pas de commission chez la plupart des brokers).
# Taille de contrat, lot minimum et valeur du point viennent du broker en direct (MT5 : tick_value / tick_size).
INDICES = {
    "NAS100": SymbolSpec("NAS100", "NAS", "USD", pip_size=1.0, digits=2, contract_size=1.0, min_lot=0.01, lot_step=0.01,
                         max_lot=100.0, typical_spread_pips=1.8, commission_per_lot=0.0, asset="index"),
}


# Actions / ETF : 1 pip = 1 centime ; 1 lot = 1 part. Ouvert seulement pendant la séance américaine (la nuit, le prix peut
# sauter par-dessus le stop à l'ouverture) : l'agent n'y prend que des petits gains, clôturés dans la séance.
STOCKS = {
    "QQQM": SymbolSpec("QQQM", "QQQM", "USD", pip_size=0.01, digits=2, contract_size=1.0, min_lot=1.0, lot_step=1.0,
                       max_lot=100_000.0, typical_spread_pips=2.0, commission_per_lot=0.0, asset="stock"),
}

# Même marché sous deux noms : QQQM suit le NASDAQ 100. « Jamais deux fois le même instrument » vaut pour le marché.
UNDERLYING = {"QQQM": "NAS100"}


def underlying(symbol: str) -> str:
    s = symbol.upper().replace("/", "")
    return UNDERLYING.get(s, s)


def get_spec(symbol: str) -> SymbolSpec:
    full = symbol.upper().replace("/", "")
    if full in INDICES:
        return INDICES[full]
    if full in STOCKS:
        return STOCKS[full]
    s = full[:6]
    base, quote = s[:3], s[3:]
    if base in ("XAU", "XAG"):
        return SymbolSpec(s, base, quote, pip_size=0.1 if base == "XAU" else 0.01, digits=2 if base == "XAU" else 3,
                          contract_size=100 if base == "XAU" else 5000, typical_spread_pips=_SPREADS.get(s, 3.0),
                          max_lot=20.0, asset="metal")
    jpy = quote == "JPY"
    return SymbolSpec(s, base, quote, pip_size=0.01 if jpy else 0.0001, digits=3 if jpy else 5,
                      contract_size=100_000, typical_spread_pips=_SPREADS.get(s, 1.5))


def quote_to_account_rate(quote: str, account_ccy: str, rates: dict[str, float]) -> float:
    """Taux pour convertir 1 unité de la devise de cotation en devise du compte.

    `rates` contient des prix récents, ex. {"USDJPY": 150.2, "EURUSD": 1.08}.
    """
    if quote == account_ccy:
        return 1.0
    direct, inverse = f"{quote}{account_ccy}", f"{account_ccy}{quote}"
    if rates.get(direct):
        return rates[direct]
    if rates.get(inverse):
        return 1.0 / rates[inverse]
    raise KeyError(f"Taux de conversion {quote}->{account_ccy} indisponible")


def value_per_price_unit(spec: SymbolSpec, price: float, account_ccy: str = "USD",
                         rates: dict[str, float] | None = None) -> float:
    """Gain/perte (devise du compte) pour 1 lot et un mouvement de 1.0 de prix."""
    rates = dict(rates or {})
    rates.setdefault(spec.name, price)
    return spec.contract_size * quote_to_account_rate(spec.quote, account_ccy, rates)


def floor_to_step(volume: float, step: float) -> float:
    n = int(volume / step + 1e-9)
    return round(n * step, 8)


def fx_market_open(now: datetime | None = None) -> bool:
    """Forex au comptant : ouvert du dimanche 22:00 UTC au vendredi 22:00 UTC (à 1 h près selon l'heure d'été)."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    wd, h = now.weekday(), now.hour  # lundi = 0 ... dimanche = 6
    return not ((wd == 4 and h >= 22) or wd == 5 or (wd == 6 and h < 22))


def fx_next_open(now: datetime | None = None) -> datetime:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if fx_market_open(now):
        return now
    days = (6 - now.weekday()) % 7
    return (now + timedelta(days=days)).replace(hour=22, minute=0, second=0, microsecond=0)
