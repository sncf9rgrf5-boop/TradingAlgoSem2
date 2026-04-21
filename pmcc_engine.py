"""
pmcc_engine.py
Phase 11: Poor Man's Covered Call (PMCC) Live Execution Engine.

Connects the real options chain module (Phase 10) to Alpaca's
trading API to submit real (paper) limit orders.

Architecture:
  PMCCEngine
    ├── scan()           → Main decision loop: assess positions, fire orders
    ├── enter_leaps()    → Buy deep ITM LEAPS call
    ├── enter_weekly()   → Sell OTM weekly call against LEAPS
    ├── close_weekly()   → Buy back the weekly short call
    ├── roll_leaps()     → Close expiring LEAPS, open fresh 90-DTE one
    └── status_report()  → Print current state of all positions

Usage:
    python pmcc_engine.py --mode paper      # Paper trade scan
    python pmcc_engine.py --mode status     # Show current positions only
"""

import os
import sys
import argparse
import math
from datetime import datetime, timedelta, date, timezone
from typing import Optional

# Our Phase 10 module
from options_chain import get_option_chain, find_contract_by_delta, get_chain_snapshot

try:
    from alpaca.trading.client import TradingClient
    from alpaca.trading.requests import LimitOrderRequest, GetOrdersRequest
    from alpaca.trading.enums import OrderSide, TimeInForce, QueryOrderStatus
except ImportError:
    raise ImportError("alpaca-py not installed. Run: pip install alpaca-py")

# ------------------------------------------------------------------ #
#  Configuration — Tune these PMCC parameters here                   #
# ------------------------------------------------------------------ #
UNDERLYING       = "SPY"
LEAPS_DELTA      = 0.80        # Target delta for LEAPS purchase
LEAPS_DTE_TARGET = 90          # Buy LEAPS with ~90 DTE
LEAPS_DTE_ROLL   = 21          # Roll LEAPS when <= 21 DTE remaining
WEEKLY_DELTA     = 0.30        # Target delta for weekly short call
WEEKLY_DTE_MIN   = 3           # Minimum DTE for weekly selection
WEEKLY_DTE_MAX   = 10          # Maximum DTE for weekly selection
CAPITAL_PCT      = 0.40        # Fraction of buying power for LEAPS
WEEKLY_TP        = 0.75        # Close weekly when 75% of credit captured
WEEKLY_SL_MULT   = 2.5         # Close weekly when debit = 2.5x original credit
SLIP_TOLERANCE   = 0.10        # Max acceptable slippage vs mid ($)

# ------------------------------------------------------------------ #
#  Credential Loader                                                  #
# ------------------------------------------------------------------ #
def _load_clients(paper: bool = True):
    env_path = "/Users/ahilannayani/Downloads/College/TradingAlgoV2/.env"
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    os.environ[k] = v.strip(' "\'')

    api_key    = os.getenv("ALPACA_API_KEY")    or os.getenv("APCA_API_KEY_ID")
    secret_key = os.getenv("ALPACA_SECRET_KEY") or os.getenv("APCA_API_SECRET_KEY")

    if not api_key or not secret_key:
        raise EnvironmentError("API credentials not found.")

    trading = TradingClient(api_key, secret_key, paper=paper)
    return trading


# ------------------------------------------------------------------ #
#  PMCC Engine                                                        #
# ------------------------------------------------------------------ #
class PMCCEngine:
    def __init__(self, paper: bool = True):
        self.paper  = paper
        self.client = _load_clients(paper=paper)
        self.mode_label = "PAPER" if paper else "LIVE"
        print(f"\n{'='*60}")
        print(f"  PMCC Execution Engine  [{self.mode_label}]")
        print(f"  Underlying : {UNDERLYING}")
        print(f"  LEAPS Δ   : {LEAPS_DELTA}  |  Weekly Δ : {WEEKLY_DELTA}")
        print(f"  TP        : {int(WEEKLY_TP*100)}%   |  SL        : {WEEKLY_SL_MULT}x")
        print(f"{'='*60}\n")

    # -------------------------------------------------------------- #
    #  Account & Position Helpers                                     #
    # -------------------------------------------------------------- #
    def get_account(self) -> dict:
        acct = self.client.get_account()
        return {
            "buying_power":   float(acct.buying_power),
            "portfolio_value": float(acct.portfolio_value),
            "cash":           float(acct.cash),
        }

    def get_positions(self) -> list[dict]:
        """Returns list of current open option positions on UNDERLYING."""
        positions = self.client.get_all_positions()
        result = []
        for p in positions:
            sym = p.symbol
            # Filter to options on our underlying (OCC symbol starts with UNDERLYING)
            if sym.startswith(UNDERLYING) and any(c in sym for c in ['C', 'P']):
                result.append({
                    "symbol":   sym,
                    "qty":      int(p.qty),
                    "side":     "long" if float(p.qty) > 0 else "short",
                    "avg_cost": float(p.avg_entry_price),
                    "market_value": float(p.market_value),
                    "unrealized_pl": float(p.unrealized_pl),
                })
        return result

    def _parse_occ(self, symbol: str) -> dict:
        """Parses an OCC symbol into its components."""
        import re
        m = re.match(r'^([A-Z]+)(\d{6})([CP])(\d{8})$', symbol)
        if not m:
            return {}
        exp_str = m.group(2)
        return {
            "underlying":  m.group(1),
            "expiry":      date(2000 + int(exp_str[:2]), int(exp_str[2:4]), int(exp_str[4:6])),
            "option_type": "call" if m.group(3) == 'C' else 'put',
            "strike":      int(m.group(4)) / 1000.0,
        }

    def _days_to_expiry(self, symbol: str) -> int:
        info = self._parse_occ(symbol)
        if not info: return 999
        return max(0, (info["expiry"] - date.today()).days)

    def _find_leaps_position(self, positions: list[dict]) -> Optional[dict]:
        """Returns the current long LEAPS call position if one exists."""
        for p in positions:
            info = self._parse_occ(p["symbol"])
            if info.get("option_type") == "call" and p["side"] == "long":
                if self._days_to_expiry(p["symbol"]) > 30:
                    return p
        return None

    def _find_weekly_position(self, positions: list[dict]) -> Optional[dict]:
        """Returns the current short weekly call position if one exists."""
        for p in positions:
            info = self._parse_occ(p["symbol"])
            if info.get("option_type") == "call" and p["side"] == "short":
                if self._days_to_expiry(p["symbol"]) <= 14:
                    return p
        return None

    # -------------------------------------------------------------- #
    #  Order Submission                                               #
    # -------------------------------------------------------------- #
    def _submit_limit_order(
        self,
        symbol: str,
        qty: int,
        side: OrderSide,
        limit_price: float,
        tag: str = ""
    ) -> Optional[str]:
        """
        Submits a DAY limit order. Returns order ID on success.
        Limit price is set at mid ± SLIP_TOLERANCE to improve fill chances.
        """
        # For buys: willing to pay mid + tolerance. For sells: accept mid - tolerance.
        if side == OrderSide.BUY:
            adjusted_limit = round(limit_price + SLIP_TOLERANCE, 2)
        else:
            adjusted_limit = round(max(0.01, limit_price - SLIP_TOLERANCE), 2)

        print(f"  {'BUY ' if side == OrderSide.BUY else 'SELL'} {qty}x {symbol}")
        print(f"       Mid: ${limit_price:.2f}  |  Limit: ${adjusted_limit:.2f}  [{tag}]")

        if self.paper:
            req = LimitOrderRequest(
                symbol=symbol,
                qty=qty,
                side=side,
                type="limit",
                time_in_force=TimeInForce.DAY,
                limit_price=adjusted_limit,
            )
            try:
                order = self.client.submit_order(req)
                print(f"       ✅ Order submitted: {order.id}")
                return str(order.id)
            except Exception as e:
                print(f"       ❌ Order failed: {e}")
                return None
        else:
            print("       ⚠️  LIVE mode — not submitting (safety block)")
            return None

    # -------------------------------------------------------------- #
    #  PMCC Actions                                                   #
    # -------------------------------------------------------------- #
    def enter_leaps(self, buying_power: float) -> bool:
        """Selects and buys the LEAPS leg."""
        print("\n[ACTION] Entering LEAPS position...")
        chain = get_option_chain(UNDERLYING, dte_min=LEAPS_DTE_TARGET - 5, dte_max=LEAPS_DTE_TARGET + 30, option_type="call")
        if chain.empty:
            print("  ❌ No LEAPS chain data available.")
            return False

        contract = find_contract_by_delta(chain, target_delta=LEAPS_DELTA, option_type="call")
        if not contract:
            print("  ❌ No suitable LEAPS contract found.")
            return False

        symbol    = contract["symbol"]
        mid_price = contract["mid"]
        contracts = max(1, math.floor((buying_power * CAPITAL_PCT) / (mid_price * 100)))

        print(f"  Contract  : {symbol}")
        print(f"  Strike    : ${contract['strike_price']:.2f}  |  Delta: {contract['delta']:.3f}")
        print(f"  Mid Price : ${mid_price:.2f}  |  Contracts: {contracts}")
        print(f"  Total Cost: ~${mid_price * 100 * contracts:,.2f}")

        order_id = self._submit_limit_order(symbol, contracts, OrderSide.BUY, mid_price, tag="LEAPS Entry")
        return order_id is not None

    def enter_weekly(self, leaps_contracts: int) -> bool:
        """Selects and sells the weekly covered call against the LEAPS."""
        print("\n[ACTION] Entering weekly short call...")
        chain = get_option_chain(UNDERLYING, dte_min=WEEKLY_DTE_MIN, dte_max=WEEKLY_DTE_MAX, option_type="call")
        if chain.empty:
            print("  ❌ No weekly chain data available.")
            return False

        contract = find_contract_by_delta(chain, target_delta=WEEKLY_DELTA, option_type="call")
        if not contract:
            print("  ❌ No suitable weekly contract found.")
            return False

        symbol    = contract["symbol"]
        mid_price = contract["mid"]
        dte       = self._days_to_expiry(symbol)

        print(f"  Contract  : {symbol}")
        print(f"  Strike    : ${contract['strike_price']:.2f}  |  Delta: {contract['delta']:.3f}  |  DTE: {dte}")
        print(f"  Credit    : ${mid_price:.2f}/share  |  Total: ~${mid_price * 100 * leaps_contracts:,.2f}")

        order_id = self._submit_limit_order(symbol, leaps_contracts, OrderSide.SELL, mid_price, tag="Weekly Entry")
        return order_id is not None

    def close_weekly(self, position: dict, reason: str = "TP/SL") -> bool:
        """Buys back the weekly short call to close the position."""
        symbol = position["symbol"]
        qty    = abs(position["qty"])
        print(f"\n[ACTION] Closing weekly short [{reason}]: {symbol}")

        snap = get_chain_snapshot(symbol)
        if not snap or snap["mid"] is None:
            print("  ❌ Could not fetch current mid price.")
            return False

        mid_price = snap["mid"]
        order_id  = self._submit_limit_order(symbol, qty, OrderSide.BUY, mid_price, tag=f"Close Weekly ({reason})")
        return order_id is not None

    def roll_leaps(self, old_position: dict, buying_power: float) -> bool:
        """Closes the expiring LEAPS and opens a fresh 90-DTE one."""
        symbol = old_position["symbol"]
        qty    = abs(old_position["qty"])
        print(f"\n[ACTION] Rolling LEAPS: {symbol}")

        snap = get_chain_snapshot(symbol)
        if snap and snap["mid"]:
            self._submit_limit_order(symbol, qty, OrderSide.SELL, snap["mid"], tag="LEAPS Roll Close")

        # Re-enter fresh LEAPS
        return self.enter_leaps(buying_power)

    # -------------------------------------------------------------- #
    #  Main Decision Loop                                             #
    # -------------------------------------------------------------- #
    def scan(self):
        """
        The core engine. Evaluates current positions and determines what action
        to take: enter LEAPS, sell weekly, roll, close, or hold.
        """
        print(f"[SCAN] {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} EST\n")

        acct      = self.get_account()
        positions = self.get_positions()

        print(f"Account Summary:")
        print(f"  Portfolio Value : ${acct['portfolio_value']:,.2f}")
        print(f"  Buying Power    : ${acct['buying_power']:,.2f}")
        print(f"  Cash            : ${acct['cash']:,.2f}\n")

        leaps_pos  = self._find_leaps_position(positions)
        weekly_pos = self._find_weekly_position(positions)

        # ---- State: No LEAPS → Enter LEAPS -----------------------
        if leaps_pos is None:
            print("[STATE] No LEAPS position found → Entering new LEAPS...")
            self.enter_leaps(acct["buying_power"])
            return

        # ---- LEAPS DTE Check → Roll if nearing expiry ------------
        leaps_dte = self._days_to_expiry(leaps_pos["symbol"])
        print(f"[STATE] LEAPS: {leaps_pos['symbol']}  |  DTE: {leaps_dte}  |  Qty: {leaps_pos['qty']}")

        if leaps_dte <= LEAPS_DTE_ROLL:
            print(f"  ⚠️  LEAPS expiring in {leaps_dte} days → Rolling...")
            self.roll_leaps(leaps_pos, acct["buying_power"])
            return

        # ---- State: LEAPS OK, No Weekly → Open Weekly ------------
        if weekly_pos is None:
            print("[STATE] No weekly short call → Entering weekly...")
            self.enter_weekly(leaps_contracts=abs(leaps_pos["qty"]))
            return

        # ---- State: Weekly Open → Check TP / SL ------------------
        weekly_dte = self._days_to_expiry(weekly_pos["symbol"])
        print(f"[STATE] Weekly: {weekly_pos['symbol']}  |  DTE: {weekly_dte}  |  Cost: ${weekly_pos['avg_cost']:.2f}")

        snap = get_chain_snapshot(weekly_pos["symbol"])
        if snap and snap["mid"] is not None:
            original_credit = abs(weekly_pos["avg_cost"])
            current_price   = snap["mid"]
            pct_captured    = 1 - (current_price / original_credit) if original_credit > 0 else 0

            print(f"  Original Credit : ${original_credit:.2f}")
            print(f"  Current Price   : ${current_price:.2f}")
            print(f"  % Captured      : {pct_captured*100:.1f}%")

            if pct_captured >= WEEKLY_TP:
                print(f"  ✅ Take-Profit hit ({pct_captured*100:.1f}% ≥ {WEEKLY_TP*100:.0f}%)!")
                self.close_weekly(weekly_pos, reason="Take Profit")
                return

            if current_price >= original_credit * WEEKLY_SL_MULT:
                print(f"  🛑 Stop-Loss hit ({current_price:.2f} ≥ {original_credit * WEEKLY_SL_MULT:.2f})!")
                self.close_weekly(weekly_pos, reason="Stop Loss")
                return

            # Expired worthless
            if weekly_dte == 0:
                print("  ✅ Weekly expired worthless → Kept full premium!")
                return

        print(f"\n[STATE] HOLD — No action needed. Next scan at market open.")
        self.status_report(positions, acct)

    # -------------------------------------------------------------- #
    #  Status Report                                                  #
    # -------------------------------------------------------------- #
    def status_report(self, positions: Optional[list] = None, acct: Optional[dict] = None):
        if acct is None:  acct = self.get_account()
        if positions is None: positions = self.get_positions()

        print(f"\n{'='*60}")
        print(f"  PMCC Status Report [{self.mode_label}]  —  {date.today()}")
        print(f"{'='*60}")
        print(f"  Portfolio Value : ${acct['portfolio_value']:,.2f}")
        print(f"  Buying Power    : ${acct['buying_power']:,.2f}")
        print(f"\n  Open Positions ({len(positions)} total):")

        if not positions:
            print("  (none)")
        for p in positions:
            dte  = self._days_to_expiry(p["symbol"])
            pl   = p["unrealized_pl"]
            sign = "+" if pl >= 0 else ""
            print(f"  {'LONG ' if p['side']=='long' else 'SHORT'} {abs(p['qty'])}x {p['symbol']}")
            print(f"         DTE: {dte}  |  Avg Cost: ${p['avg_cost']:.2f}  |  P&L: {sign}${pl:,.2f}")
        print(f"{'='*60}\n")


# ------------------------------------------------------------------ #
#  CLI Entry Point                                                    #
# ------------------------------------------------------------------ #
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="PMCC Execution Engine")
    parser.add_argument("--mode",   default="paper",  choices=["paper", "live", "status"])
    args = parser.parse_args()

    if args.mode == "status":
        engine = PMCCEngine(paper=True)
        engine.status_report()
    elif args.mode == "paper":
        engine = PMCCEngine(paper=True)
        engine.scan()
    elif args.mode == "live":
        print("\n⚠️  LIVE mode is disabled in this build.")
        print("   Run paper trading for 30 days minimum before enabling live.\n")
        sys.exit(1)
