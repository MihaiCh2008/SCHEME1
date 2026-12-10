"""Read-only Solana on-chain data: mint authorities, Token-2022 extensions and largest holders.

Uses standard read-only JSON-RPC methods (no keys, no signing, no transactions sent):
``getAccountInfo`` (jsonParsed mint), ``getTokenLargestAccounts`` (top 20 token accounts) and
``getMultipleAccounts`` (owners of those accounts) for token safety; ``getSignaturesForAddress`` and
``getTransaction`` to read the trades of wallets the user follows (copy trading). Each costs 1 Helius credit.

The RPC URL comes from ``SCHEME1_SOLANA_RPC_URL`` (default: the public mainnet endpoint).
Provider URLs such as Helius carry an API key, so the URL is never logged or put in an error.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from scheme1.contracts import HolderBalance, TokenOnchainInfo
from scheme1.data.http import HttpError, PacedClient, RetryPolicy, UrllibTransport
from scheme1.data.providers.base import ProviderError

DEFAULT_RPC_URL = "https://api.mainnet-beta.solana.com"
# An answer that asks us to slow down is tried again after these waits, then given up (fail closed).
# Helius sends one as an error inside an HTTP 200 answer, e.g. to getTokenLargestAccounts for a coin with
# very many holders: "Request deprioritized due to number of accounts requested. Slow down ..." (Stage 9).
SLOW_DOWN_WAITS_S = (2.0, 5.0)
TOKEN_PROGRAMS = {
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA": "spl-token",
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb": "spl-token-2022",
}

# ------------------------------------------------------------------ addresses

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_P = 2**255 - 19
_D = (-121665 * pow(121666, _P - 2, _P)) % _P


def b58decode(text: str) -> bytes:
    n = 0
    for ch in text:
        idx = _B58.find(ch)
        if idx < 0:
            raise ValueError(f"not base58: {ch!r}")
        n = n * 58 + idx
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\0" * (len(text) - len(text.lstrip("1"))) + body


def is_on_curve(address: str) -> bool:
    """True for a normal wallet key, False for a program-derived address (PDA).

    Same test as Solana's ``Pubkey::is_on_curve`` (curve25519-dalek ``CompressedEdwardsY::decompress``):
    y is reduced mod p and the point is valid when (y^2 - 1) / (d*y^2 + 1) has a square root mod p.
    """
    raw = b58decode(address)
    if len(raw) != 32:
        raise ValueError(f"expected 32 bytes, got {len(raw)}")
    y = (int.from_bytes(raw, "little") & ((1 << 255) - 1)) % _P
    y2 = y * y % _P
    # d*y^2 + 1 is never 0: that would need -1/d to be a square, and d is not a square mod p.
    x2 = (y2 - 1) * pow((_D * y2 + 1) % _P, _P - 2, _P) % _P
    return x2 == 0 or pow(x2, (_P - 1) // 2, _P) == 1


# ------------------------------------------------------------------------ RPC


def _asks_to_slow_down(error: Any) -> bool:
    """A JSON-RPC error that only says the server is busy or we ask too often (not a bad request)."""
    if not isinstance(error, dict):
        return False
    message = str(error.get("message", "")).lower()
    return error.get("code") == 429 or any(w in message for w in ("deprioritized", "slow down", "too many requests"))


class SolanaRpc:
    name = "solana_rpc"

    def __init__(self, client: PacedClient | None = None, url: str | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 holders_max_age: timedelta = timedelta(minutes=10)):
        self._url = url or os.environ.get("SCHEME1_SOLANA_RPC_URL") or DEFAULT_RPC_URL
        # The public endpoint allows roughly 100 requests per 10 s per IP; 2 per second stays well clear.
        self._client = client or PacedClient(UrllibTransport(), min_interval_s=0.5, retry=RetryPolicy(),
                                             headers={"User-Agent": "scheme1-paper-desk/0.1"})
        self._now = now
        self._next_id = 0
        # The last holder list read per mint, kept while it is at most holders_max_age old (see token_info).
        self._holders_max_age = holders_max_age
        self._last_holders: dict[str, TokenOnchainInfo] = {}

    def _call(self, method: str, params: list[Any]) -> Any:
        self._next_id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params}).encode()
        for wait in (*SLOW_DOWN_WAITS_S, None):
            try:
                resp = self._client.post(self._url, body)
            except HttpError as err:  # err never contains the URL
                raise ProviderError(self.name, err.reason, f"{method}: {err.detail} (status={err.status})") from err
            try:
                payload = json.loads(resp.body)
            except ValueError as err:
                raise ProviderError(self.name, "bad_payload", f"{method}: {err}") from err
            if isinstance(payload, dict) and "result" in payload and "error" not in payload:
                return payload["result"]
            detail = payload.get("error") if isinstance(payload, dict) else payload
            if wait is None or not _asks_to_slow_down(detail):
                raise ProviderError(self.name, "rpc_error", f"{method}: {str(detail)[:200]}")
            self._client.wait(wait)

    def signatures(self, address: str, *, until: str | None = None, before: str | None = None,
                   limit: int = 100) -> list[dict[str, Any]]:
        """Newest first: transactions that mention ``address`` (signed by it or not), back to ``until``."""
        options: dict[str, Any] = {"limit": limit}
        if until:
            options["until"] = until
        if before:
            options["before"] = before
        result = self._call("getSignaturesForAddress", [address, options])
        if not isinstance(result, list):
            raise ProviderError(self.name, "bad_payload", "getSignaturesForAddress: not a list")
        return result

    def transactions_for(self, address: str, start: datetime, end: datetime,
                         page: str | None = None) -> tuple[list[dict[str, Any]], str | None]:
        """Helius ``getTransactionsForAddress``: up to 100 full, successful transactions that mention ``address``
        with ``start <= blockTime < end``, oldest first, and the token for the next page (or None).
        10 credits per call: far cheaper than one ``getTransaction`` each for busy wallets (backtests)."""
        return self._transactions(address, {"blockTime": {"gte": int(start.timestamp()), "lt": int(end.timestamp())}},
                                  page)

    def transactions_from_slot(self, address: str, slot: int,
                               page: str | None = None) -> tuple[list[dict[str, Any]], str | None]:
        """Like ``transactions_for``, from ``slot`` on (that slot included). Fewer than 100 means there are no
        more for now (Helius gives a next-page token even then). The live watcher uses it for wallets that
        other people's failed transactions flood."""
        return self._transactions(address, {"slot": {"gte": slot}}, page)

    def _transactions(self, address: str, filters: dict[str, Any],
                      page: str | None) -> tuple[list[dict[str, Any]], str | None]:
        options: dict[str, Any] = {
            "transactionDetails": "full", "sortOrder": "asc", "limit": 100, "encoding": "jsonParsed",
            "maxSupportedTransactionVersion": 1, "filters": {**filters, "status": "succeeded"}}
        if page:
            options["paginationToken"] = page
        result = self._call("getTransactionsForAddress", [address, options])
        try:
            return list(result["data"]), result.get("paginationToken")
        except (KeyError, TypeError) as err:
            raise ProviderError(self.name, "bad_payload", f"getTransactionsForAddress: {err}") from err

    def transaction(self, signature: str) -> dict[str, Any] | None:
        """One transaction, jsonParsed. ``None`` if the node doesn't have it (yet)."""
        # Version 1 transactions exist since 2026; asking for less makes the node refuse them.
        return self._call("getTransaction", [signature, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1,
                                                         "commitment": "confirmed"}])

    def token_info(self, mint: str, with_holders: bool = True) -> TokenOnchainInfo:
        """The mint's settings and its largest holders.

        If the holder lookup fails (Helius can stay busy for longer than the retries, Stage 9), the last holder
        list read for this mint is used while it is at most ``holders_max_age`` old: 10 minutes, the age the
        safety checks accept for on-chain data. The answer is then dated to that older read, so the checks'
        age rule still applies, and ``holders_error`` says so. With no such list the holders stay unknown
        (``None``), and the holder check is unverified (fail closed)."""
        info = self._read_token(mint, with_holders)
        self._last_holders = {m: i for m, i in self._last_holders.items()
                              if info.retrieved_at - i.retrieved_at <= self._holders_max_age}
        if info.holders is not None:
            self._last_holders[mint] = info
        elif with_holders and mint in self._last_holders:
            last = self._last_holders[mint]
            info = info.model_copy(update={
                "holders": last.holders, "accounts_seen": last.accounts_seen,
                "smallest_account_seen": last.smallest_account_seen, "retrieved_at": last.retrieved_at,
                "holders_error": f"{info.holders_error}; the holder list read at {last.retrieved_at:%H:%M:%S} UTC is used",
            })
        return info

    def _read_token(self, mint: str, with_holders: bool) -> TokenOnchainInfo:
        if len(b58decode(mint)) != 32:  # mints can be PDAs, so only the length is checked
            raise ValueError("not a 32-byte Solana address")
        try:
            account = self._call("getAccountInfo", [mint, {"encoding": "jsonParsed"}])["value"]
            if account is None:
                raise ProviderError(self.name, "not_found", f"no account {mint}")
            program = TOKEN_PROGRAMS.get(account.get("owner"))
            parsed = account["data"]["parsed"]
            if program is None or parsed.get("type") != "mint":
                raise ProviderError(self.name, "not_a_mint", f"{mint} is not a token mint")
            info = parsed["info"]

            holders: tuple[HolderBalance, ...] | None = None
            holders_error = ""
            addresses: list[str] = []
            amounts: dict[str, int] = {}
            try:
                if not with_holders:
                    raise ProviderError(self.name, "skipped", "holder lookup not asked for")
                largest = self._call("getTokenLargestAccounts", [mint])["value"]
            except ProviderError as err:
                if err.reason == "bad_payload":
                    raise
                # The mint checks are still valid; only holder_concentration stays unverified.
                holders_error = f"holder lookup failed: {err.reason} ({err.detail[:120]})"  # detail never has the URL
            else:
                addresses = [a["address"] for a in largest]
                amounts = {a["address"]: int(a["amount"]) for a in largest}
                owners: dict[str, int] = {}
                if addresses:
                    accounts = self._call("getMultipleAccounts", [addresses, {"encoding": "jsonParsed"}])["value"]
                    for address, acc in zip(addresses, accounts):
                        acc_info = acc["data"]["parsed"]["info"] if acc else None
                        if not acc_info or acc_info.get("mint") != mint:
                            raise ProviderError(self.name, "bad_payload", f"token account {address} missing or for another mint")
                        owners[acc_info["owner"]] = owners.get(acc_info["owner"], 0) + amounts[address]
                holders = tuple(sorted(
                    (HolderBalance(owner=o, amount=a, program_controlled=not is_on_curve(o)) for o, a in owners.items()),
                    key=lambda h: h.amount, reverse=True,
                ))
        except (KeyError, TypeError, ValueError, AttributeError) as err:
            raise ProviderError(self.name, "bad_payload", f"{type(err).__name__}: {err}") from err

        return TokenOnchainInfo(
            mint=mint, retrieved_at=self._now(), token_program=program,
            supply=int(info["supply"]), decimals=int(info["decimals"]),
            mint_authority=info.get("mintAuthority"), freeze_authority=info.get("freezeAuthority"),
            extensions=tuple(e.get("extension", "?") for e in info.get("extensions", []) or []),
            holders=holders, holders_error=holders_error, accounts_seen=len(addresses),
            smallest_account_seen=min(amounts.values(), default=0),
        )
