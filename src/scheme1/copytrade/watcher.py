"""Watch the wallets of traders the user follows, and report their new trades.

Each poll asks the RPC node for the transactions that mention each wallet since the last one seen
(the cursor), reads them oldest first and keeps the ones ``parse_trade`` accepts.

- The first poll of a wallet only remembers where "now" is: trades from before the desk started are
  never copied.
- **Busy wallets:** when 100 or more transactions mention a wallet since the cursor, the poll reads only
  the successful ones, from the cursor's slot on (Helius ``getTransactionsForAddress``). trader1's wallet
  gets about 1,600 failed transactions a minute from other people's bots (2026-12-09); reading the newest
  300 signatures, as before, saw none of its trades. At most ``busy_pages`` × 100 a poll; the rest are read
  on the next poll, as the cursor only moves past what was read.
- If the node can't return a transaction yet, the cursor stops before it, so it's read on the next poll.
- A failing wallet doesn't stop the others; its cursor stays where it was.

Cost (Helius free plan: 1M credits/month): 1 credit per page of signatures and 1 per transaction read; a
busy wallet 10 credits per page of successful transactions (trader1: about 11 credits a minute, ~16,000 a day).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from scheme1.contracts import TraderTrade
from scheme1.copytrade.parse import parse_trade
from scheme1.data.providers.base import ProviderError
from scheme1.safety.solana import SolanaRpc, b58decode


@dataclass(frozen=True)
class Trader:
    name: str
    wallet: str

    def __post_init__(self) -> None:
        try:
            ok = len(b58decode(self.wallet)) == 32
        except ValueError:
            ok = False
        if not ok:
            raise ValueError(f"{self.name}: {self.wallet!r} is not a Solana address")


def load_traders(path: Path | str) -> list[Trader]:
    """One trader per line: ``name address``, or just the address (named trader1, trader2, ... by position).
    ``#`` starts a comment."""
    traders = []
    for line in Path(path).read_text().splitlines():
        parts = line.split("#", 1)[0].split()
        if not parts:
            continue
        name, wallet = (parts[0], parts[1]) if len(parts) > 1 else (f"trader{len(traders) + 1}", parts[0])
        traders.append(Trader(name, wallet))
    if len({t.wallet for t in traders}) != len(traders):
        raise ValueError("the same wallet is listed twice")
    if len({t.name for t in traders}) != len(traders):
        raise ValueError("two traders have the same name")
    return traders


@dataclass
class PollResult:
    trades: list[TraderTrade] = field(default_factory=list)
    cursors: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    reads: int = 0  # RPC calls made (≈ Helius credits)


class TraderWatcher:
    def __init__(self, rpc: SolanaRpc, traders: list[Trader], busy_pages: int = 3):
        self.rpc = rpc
        self.traders = traders
        self.busy_pages = busy_pages
        self._cursor_slot: dict[str, tuple[str, int]] = {}  # wallet -> (cursor, its slot): saves a lookup

    def poll(self, cursors: dict[str, str]) -> PollResult:
        result = PollResult(cursors=dict(cursors))
        for t in self.traders:
            try:
                self._poll_one(t, result)
            except ProviderError as err:
                result.notes.append(f"{t.name}: could not read the wallet ({err.reason}); trying again next time")
        return result

    def _poll_one(self, t: Trader, result: PollResult) -> None:
        cursor = result.cursors.get(t.wallet)
        page = self.rpc.signatures(t.wallet, until=cursor, limit=100)
        result.reads += 1
        if cursor is None:
            if page:
                self._move(t, result, page[0]["signature"], page[0].get("slot"))
            result.notes.append(f"{t.name}: watching from now on")
            return
        if len(page) == 100:
            self._poll_busy(t, cursor, page, result)
            return
        for entry in reversed(page):
            if entry.get("err") is None:
                tx = self.rpc.transaction(entry["signature"])
                result.reads += 1
                if tx is None:
                    result.notes.append(f"{t.name}: a transaction isn't available yet; reading it next time")
                    return
                trade = parse_trade(tx, t.wallet, t.name)
                if trade is not None:
                    result.trades.append(trade)
            self._move(t, result, entry["signature"], entry.get("slot"))

    def _poll_busy(self, t: Trader, cursor: str, newest: list[dict], result: PollResult) -> None:
        """100 or more transactions mention the wallet since ``cursor``: read only the successful ones, from the
        cursor's slot on, oldest first."""
        known = self._cursor_slot.get(t.wallet)
        if known is not None and known[0] == cursor:
            slot = known[1]
        else:  # a cursor saved by an earlier run: find its slot (failed transactions can be read too)
            tx = self.rpc.transaction(cursor)
            result.reads += 1
            if tx is None:
                slot = newest[-1]["slot"]
                result.notes.append(f"{t.name}: the last transaction read can't be found; reading from 100 "
                                    "transactions ago, some trades may be missed")
            else:
                slot = tx["slot"]
        page = None
        for n in range(self.busy_pages):
            txs, page = self.rpc.transactions_from_slot(t.wallet, slot, page)
            result.reads += 1
            more = len(txs) == 100
            if n == 0:  # leave out what was read before: up to the cursor, or its whole slot if it isn't listed
                sigs = [x["transaction"]["signatures"][0] for x in txs]
                txs = txs[sigs.index(cursor) + 1:] if cursor in sigs else [x for x in txs if x["slot"] > slot]
            for x in txs:
                trade = parse_trade(x, t.wallet, t.name)
                if trade is not None:
                    result.trades.append(trade)
                self._move(t, result, x["transaction"]["signatures"][0], x["slot"])
            if not more:
                return
        result.notes.append(f"{t.name}: more than {100 * self.busy_pages} successful transactions; "
                            "reading the rest next minute")

    def _move(self, t: Trader, result: PollResult, signature: str, slot: int | None) -> None:
        result.cursors[t.wallet] = signature
        if slot is not None:
            self._cursor_slot[t.wallet] = (signature, slot)
        else:
            self._cursor_slot.pop(t.wallet, None)
