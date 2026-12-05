import json
import os
import sqlite3
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx


PROJECT_ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = PROJECT_ROOT / "registry.json"
DATABASE_PATH = PROJECT_ROOT / "payments" / "payments.db"
WALLET_NAMES = (
    "payer",
    "user",
    "escrow",
    "merchant_a",
    "merchant_b",
    "merchant_c",
)
LAMPORTS_PER_SOL = 1_000_000_000


@dataclass
class BalanceRow:
    wallet: str
    sol: str = "-"
    tgel: str = "-"


def load_env_file() -> None:
    env_path = PROJECT_ROOT / ".env"
    if not env_path.exists():
        return
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        print(f"[!] Could not read .env: {exc}", file=sys.stderr)
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        name, separator, value = line.partition("=")
        if not separator or not name.strip():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        # Preserve values supplied directly by the shell or process manager.
        os.environ.setdefault(name.strip(), value)


class SolanaRPC:
    def __init__(self, client: httpx.Client, url: str) -> None:
        self.client = client
        self.url = url
        self.request_id = 0

    def call(self, method: str, params: list[Any]) -> Any:
        self.request_id += 1
        response = self.client.post(
            self.url,
            json={
                "jsonrpc": "2.0",
                "id": self.request_id,
                "method": method,
                "params": params,
            },
        )
        response.raise_for_status()
        body = response.json()
        if "error" in body:
            raise RuntimeError(f"Solana RPC {method} failed: {body['error']}")
        return body["result"]


def reset_database() -> None:
    if not DATABASE_PATH.exists():
        return
    try:
        connection = sqlite3.connect(DATABASE_PATH, timeout=10)
        try:
            with connection:
                # Clear payment state only; never remove keys or the public registry.
                table = connection.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name = 'payments'"
                ).fetchone()
                if table is not None:
                    cursor = connection.execute("DELETE FROM payments")
                    print(
                        "Reset local payments database "
                        f"({cursor.rowcount} payment rows cleared)."
                    )
        finally:
            connection.close()
    except sqlite3.Error as exc:
        print(f"[!] Could not reset local payments database: {exc}", file=sys.stderr)


def load_registry() -> dict[str, Any]:
    try:
        registry = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
        if not isinstance(registry, dict):
            raise ValueError("registry root must be a JSON object")
        return registry
    except (OSError, ValueError) as exc:
        print(f"[!] Could not load registry.json: {exc}", file=sys.stderr)
        return {}


def query_sol_balance(rpc: SolanaRPC, wallet: str, address: str) -> str:
    try:
        result = rpc.call(
            "getBalance", [address, {"commitment": "confirmed"}]
        )
        sol = Decimal(result["value"]) / LAMPORTS_PER_SOL
        return f"{sol:.4f}"
    except (
        httpx.HTTPError,
        RuntimeError,
        KeyError,
        TypeError,
        ValueError,
        ArithmeticError,
    ) as exc:
        print(f"[!] {wallet} SOL balance unavailable: {exc}", file=sys.stderr)
        return "ERR"


def query_tgel_balance(rpc: SolanaRPC, wallet: str, address: str) -> str:
    try:
        result = rpc.call(
            "getTokenAccountBalance",
            [address, {"commitment": "confirmed"}],
        )["value"]
        decimals = int(result["decimals"])
        if decimals < 0:
            raise ValueError("token decimals cannot be negative")
        tgel = Decimal(result["amount"]) / (10**decimals)
        return f"{tgel:,.{decimals}f}"
    except (
        httpx.HTTPError,
        RuntimeError,
        KeyError,
        TypeError,
        ValueError,
        ArithmeticError,
    ) as exc:
        print(f"[!] {wallet} tGEL balance unavailable: {exc}", file=sys.stderr)
        return "ERR"


def collect_balances(rpc: SolanaRPC, registry: dict[str, Any]) -> list[BalanceRow]:
    wallets = registry.get("wallets", {})
    token_accounts = registry.get("token_accounts", {})
    if not isinstance(wallets, dict):
        wallets = {}
    if not isinstance(token_accounts, dict):
        token_accounts = {}

    balances = []
    for name in WALLET_NAMES:
        # A missing wallet/account affects only its own cell in the summary.
        row = BalanceRow(name)
        wallet_address = wallets.get(name)
        token_address = token_accounts.get(name)
        if wallet_address:
            row.sol = query_sol_balance(rpc, name, wallet_address)
        else:
            print(f"[!] {name} wallet missing from registry.json", file=sys.stderr)
            row.sol = "ERR"
        if token_address:
            row.tgel = query_tgel_balance(rpc, name, token_address)
        else:
            print(f"[!] {name} token account missing from registry.json", file=sys.stderr)
            row.tgel = "ERR"
        balances.append(row)
    return balances


def main() -> None:
    load_env_file()
    rpc_url = os.getenv("SOLANA_RPC_URL") or "https://api.devnet.solana.com"
    reset_database()
    registry = load_registry()

    try:
        with httpx.Client(timeout=10) as client:
            balances = collect_balances(SolanaRPC(client, rpc_url), registry)
    except httpx.HTTPError as exc:
        print(f"[!] Could not connect to Solana RPC: {exc}", file=sys.stderr)
        balances = [BalanceRow(name, "ERR", "ERR") for name in WALLET_NAMES]

    print(f"\nTrustCart Devnet balances ({rpc_url})")
    print(f"{'Wallet':<12} {'SOL':>14} {'tGEL':>20}")
    print(f"{'-' * 12} {'-' * 14} {'-' * 20}")
    for row in balances:
        print(f"{row.wallet:<12} {row.sol:>14} {row.tgel:>20}")


if __name__ == "__main__":
    main()
