"""
options_chain.py
Phase 10: Real Alpaca Options Chain Data Module.

Replaces Black-Scholes synthetic pricing with live/snapshot options data.
Provides:
  - get_option_chain()    → fetch real chain for a symbol + expiry window
  - find_contract_by_delta() → select nearest contract to a target delta
  - get_contract_mid()    → return the real mid-price of an OCC contract
  - build_occ_symbol()    → generate OCC symbol strings programmatically
"""

import os
import math
from datetime import datetime, timedelta, date
from typing import Optional, Literal
import pandas as pd

try:
    from alpaca.data.historical.option import OptionHistoricalDataClient
    from alpaca.data.requests import OptionChainRequest, OptionSnapshotRequest, OptionLatestQuoteRequest
except ImportError:
    raise ImportError("alpaca-py not installed. Run: pip install alpaca-py")


def _load_credentials():
    env_path = "/Users/ahilannayani/Downloads/College/TradingAlgoV2/.env"
    if os.path.exists(env_path):
        with open(env_path, 'r') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    os.environ[k] = v.strip(' "\'')
    # Support both naming conventions
    api_key    = (os.getenv("ALPACA_API_KEY")    or os.getenv("APCA_API_KEY_ID"))
    secret_key = (os.getenv("ALPACA_SECRET_KEY") or os.getenv("APCA_API_SECRET_KEY"))
    if not api_key or not secret_key:
        raise EnvironmentError("Alpaca API credentials not found in environment or .env file.")
    return api_key, secret_key


def build_occ_symbol(
    underlying: str,
    expiry: date,
    option_type: Literal['call', 'put'],
    strike: float
) -> str:
    """
    Builds a standard OCC option symbol.
    Format: {UNDERLYING}{YY}{MM}{DD}{C|P}{8-digit strike * 1000}
    Example: SPY250425C00520000
    """
    exp_str   = expiry.strftime("%y%m%d")
    type_char = 'C' if option_type == 'call' else 'P'
    # Strike is formatted as 8 digits representing price * 1000
    strike_int = int(round(strike * 1000))
    strike_str = f"{strike_int:08d}"
    return f"{underlying.upper()}{exp_str}{type_char}{strike_str}"


def get_option_chain(
    underlying: str,
    dte_min: int = 5,
    dte_max: int = 100,
    option_type: Optional[Literal['call', 'put']] = None,
    feed: str = "indicative"
) -> pd.DataFrame:
    """
    Fetches the real option chain snapshot for `underlying` with expiry
    between dte_min and dte_max days from today.

    Returns a DataFrame with columns:
        symbol, expiration_date, strike_price, option_type,
        delta, gamma, theta, vega, implied_volatility,
        bid, ask, mid, open_interest, volume
    """
    api_key, secret_key = _load_credentials()
    client = OptionHistoricalDataClient(api_key, secret_key)

    today     = datetime.now().date()  # local date is fine for expiry filtering
    exp_start = today + timedelta(days=dte_min)
    exp_end   = today + timedelta(days=dte_max)

    req = OptionChainRequest(
        underlying_symbol=underlying,
        expiration_date_gte=exp_start,
        expiration_date_lte=exp_end,
        type=option_type,            # 'call', 'put', or None for both
        feed=feed,
    )
    raw = client.get_option_chain(req)  # Returns dict[symbol -> OptionSnapshot]

    rows = []
    for symbol, snap in raw.items():
        greeks = snap.greeks
        quote  = snap.latest_quote
        # Parse expiry, type, strike directly from the OCC symbol string
        # Format: UNDERLYING YY MM DD C|P XXXXXXXX
        # e.g. SPY260504C00672000
        try:
            underlying_len = len(symbol.rstrip('0123456789CP')) - 6  # strip date+type+strike
            # Safer: find where the 6-digit date starts (after letters)
            import re
            m = re.match(r'^([A-Z]+)(\d{6})([CP])(\d{8})$', symbol)
            if m:
                exp_str    = m.group(2)  # YYMMDD
                type_char  = m.group(3)  # C or P
                strike_raw = int(m.group(4))  # strike * 1000
                exp_date   = date(2000 + int(exp_str[:2]), int(exp_str[2:4]), int(exp_str[4:6]))
                opt_type   = 'call' if type_char == 'C' else 'put'
                strike     = strike_raw / 1000.0
            else:
                exp_date, opt_type, strike = None, None, None
        except Exception:
            exp_date, opt_type, strike = None, None, None

        rows.append({
            "symbol":             symbol,
            "expiration_date":    exp_date,
            "strike_price":       strike,
            "option_type":        opt_type,
            "implied_volatility": snap.implied_volatility,
            "delta":              greeks.delta  if greeks else None,
            "gamma":              greeks.gamma  if greeks else None,
            "theta":              greeks.theta  if greeks else None,
            "vega":               greeks.vega   if greeks else None,
            "bid":                quote.bid_price if quote else None,
            "ask":                quote.ask_price if quote else None,
            "mid":                ((quote.bid_price + quote.ask_price) / 2) if (quote and quote.bid_price and quote.ask_price) else None,
        })

    df = pd.DataFrame(rows)
    if df.empty:
        return df

    df = df.dropna(subset=["delta", "strike_price", "mid"])
    df["delta"]        = df["delta"].astype(float)
    df["strike_price"] = df["strike_price"].astype(float)
    df["mid"]          = df["mid"].astype(float)
    return df.reset_index(drop=True)


def find_contract_by_delta(
    chain: pd.DataFrame,
    target_delta: float,
    option_type: Literal['call', 'put'],
    expiry_date: Optional[date] = None
) -> Optional[dict]:
    """
    From a real option chain DataFrame, finds the contract
    whose delta is closest to `target_delta`.

    For calls: target_delta > 0  (e.g. 0.80 LEAPS, 0.30 weekly)
    For puts:  target_delta < 0  (e.g. -0.20 OTM put)

    If expiry_date is provided, filters to that exact expiry first.
    Returns a dict with the matching row, or None if chain is empty.
    """
    if chain.empty:
        return None

    subset = chain[chain["option_type"] == option_type].copy()

    if expiry_date is not None:
        subset = subset[subset["expiration_date"] == expiry_date]

    if subset.empty:
        return None

    subset["delta_diff"] = (subset["delta"] - target_delta).abs()
    best = subset.loc[subset["delta_diff"].idxmin()]
    return best.to_dict()


def get_contract_mid(occ_symbol: str) -> Optional[float]:
    """
    Fetches the current real-time mid-price for a specific OCC option symbol.
    Returns None if quote is unavailable.
    """
    api_key, secret_key = _load_credentials()
    client = OptionHistoricalDataClient(api_key, secret_key)

    req  = OptionLatestQuoteRequest(symbol_or_symbols=occ_symbol)
    resp = client.get_option_latest_quote(req)

    if occ_symbol not in resp:
        return None

    quote = resp[occ_symbol]
    if quote.bid_price and quote.ask_price:
        return round((quote.bid_price + quote.ask_price) / 2, 4)
    return None


def get_chain_snapshot(occ_symbol: str) -> Optional[dict]:
    """
    Fetches a full snapshot (greeks + quote + IV) for one specific OCC contract.
    """
    api_key, secret_key = _load_credentials()
    client = OptionHistoricalDataClient(api_key, secret_key)

    req  = OptionSnapshotRequest(symbol_or_symbols=occ_symbol)
    resp = client.get_option_snapshot(req)

    if occ_symbol not in resp:
        return None

    snap   = resp[occ_symbol]
    greeks = snap.greeks
    quote  = snap.latest_quote
    return {
        "symbol":             occ_symbol,
        "implied_volatility": snap.implied_volatility,
        "delta":              greeks.delta  if greeks else None,
        "gamma":              greeks.gamma  if greeks else None,
        "theta":              greeks.theta  if greeks else None,
        "vega":               greeks.vega   if greeks else None,
        "bid":                quote.bid_price if quote else None,
        "ask":                quote.ask_price if quote else None,
        "mid":                ((quote.bid_price + quote.ask_price) / 2) if (quote and quote.bid_price and quote.ask_price) else None,
    }


# ------------------------------------------------------------------ #
#  Quick smoke test                                                   #
# ------------------------------------------------------------------ #
if __name__ == "__main__":
    print("Phase 10 — Real Options Chain Module Test\n")

    # 1. Fetch SPY chain: 5–100 DTE
    print("Fetching SPY call chain (5–100 DTE)...")
    chain = get_option_chain("SPY", dte_min=5, dte_max=100, option_type="call")
    print(f"  → {len(chain)} call contracts returned.\n")

    if not chain.empty:
        print("Sample records:")
        print(chain[["symbol", "expiration_date", "strike_price", "delta", "mid", "implied_volatility"]].head(10).to_string(index=False))

        # 2. Find nearest 0.80-delta LEAPS call
        print("\nFinding nearest 0.80-delta LEAPS call...")
        leaps = find_contract_by_delta(chain, target_delta=0.80, option_type="call")
        if leaps:
            print(f"  → LEAPS contract : {leaps['symbol']}")
            print(f"     Strike        : {leaps['strike_price']}")
            print(f"     Delta         : {leaps['delta']:.3f}")
            print(f"     Mid Price     : ${leaps['mid']:.2f}")
            print(f"     IV            : {leaps.get('implied_volatility', 'N/A')}")

        # 3. Find nearest 0.30-delta weekly call
        print("\nFinding nearest 0.30-delta weekly call (5–10 DTE)...")
        weekly_chain = get_option_chain("SPY", dte_min=3, dte_max=14, option_type="call")
        weekly = find_contract_by_delta(weekly_chain, target_delta=0.30, option_type="call")
        if weekly:
            print(f"  → Weekly contract: {weekly['symbol']}")
            print(f"     Strike        : {weekly['strike_price']}")
            print(f"     Delta         : {weekly['delta']:.3f}")
            print(f"     Mid Price     : ${weekly['mid']:.2f}")

        # 4. Get snapshot of best LEAPS contract
        if leaps:
            print(f"\nFetching full snapshot for {leaps['symbol']}...")
            snap = get_chain_snapshot(leaps['symbol'])
            if snap:
                for k, v in snap.items():
                    print(f"  {k:25s}: {v}")
