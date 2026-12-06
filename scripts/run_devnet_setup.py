import base64
import json
import os
import struct
import sys
import time
from pathlib import Path

import httpx
from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import Message
from solders.pubkey import Pubkey
from solders.system_program import CreateAccountParams, create_account
from solders.transaction import Transaction


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_env_file():
    env_path = PROJECT_ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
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
        os.environ.setdefault(name.strip(), value)


load_env_file()
RPC_URL = os.getenv("SOLANA_RPC_URL", "https://api.devnet.solana.com")
KEYS_DIR = PROJECT_ROOT / "payments" / ".keys"
REGISTRY_PATH = PROJECT_ROOT / "registry.json"
MERCHANT_REGISTRY_PATH = Path(
    os.getenv("MERCHANT_REGISTRY_PATH", "merchant/data/registry.json")
)
if not MERCHANT_REGISTRY_PATH.is_absolute():
    MERCHANT_REGISTRY_PATH = PROJECT_ROOT / MERCHANT_REGISTRY_PATH
WALLET_NAMES = ("payer", "user", "escrow")
MERCHANT_WALLETS = {
    "shop_a": "merchant_a",
    "shop_b": "merchant_b",
    "shop_c": "merchant_c",
}
DECIMALS = 6
INITIAL_USER_TGEL = 10_000
LAMPORTS_PER_SOL = 1_000_000_000
MINT_SPACE = 82

TOKEN_PROGRAM_ID = Pubkey.from_string("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
ASSOCIATED_TOKEN_PROGRAM_ID = Pubkey.from_string(
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
)
SYSTEM_PROGRAM_ID = Pubkey.from_string("11111111111111111111111111111111")
RENT_SYSVAR_ID = Pubkey.from_string("SysvarRent111111111111111111111111111111111")


class SolanaRPC:
    def __init__(self, client):
        self.client = client
        self.request_id = 0

    def call(self, method, params):
        self.request_id += 1
        payload = {
            "jsonrpc": "2.0",
            "id": self.request_id,
            "method": method,
            "params": params,
        }
        backoff = (1.5, 3, 6)
        for attempt in range(len(backoff) + 1):
            try:
                response = self.client.post(RPC_URL, json=payload)
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 429 or attempt == len(backoff):
                    raise
                time.sleep(backoff[attempt])
                continue

            body = response.json()
            if "error" in body:
                error = body["error"]
                if not self._is_rate_limit_error(error):
                    raise RuntimeError(f"Solana RPC {method} failed: {error}")
                if attempt == len(backoff):
                    raise RuntimeError(
                        f"Solana RPC {method} remained rate-limited: {error}"
                    )
                time.sleep(backoff[attempt])
                continue
            return body["result"]

    @staticmethod
    def _is_rate_limit_error(error):
        if isinstance(error, dict) and error.get("code") == -32429:
            return True
        message = str(error).lower()
        return any(
            marker in message
            for marker in (
                "429",
                "rate limit",
                "too many request",
                "throttl",
                "request limit",
            )
        )

    def confirm(self, signature):
        deadline = time.time() + 90
        while time.time() < deadline:
            result = self.call(
                "getSignatureStatuses",
                [[signature], {"searchTransactionHistory": True}],
            )
            status = result["value"][0]
            if status is not None:
                if status.get("err") is not None:
                    raise RuntimeError(
                        f"Transaction {signature} failed on-chain: {status['err']}"
                    )
                if status.get("confirmationStatus") in {"confirmed", "finalized"}:
                    return
            time.sleep(1.5)
        raise RuntimeError(f"Timed out waiting for transaction {signature}")

    def send(self, instructions, signers, payer):
        blockhash_result = self.call(
            "getLatestBlockhash", [{"commitment": "confirmed"}]
        )
        blockhash = Hash.from_string(blockhash_result["value"]["blockhash"])
        message = Message.new_with_blockhash(instructions, payer.pubkey(), blockhash)
        transaction = Transaction.new_unsigned(message)
        transaction.sign(signers, blockhash)
        signature = str(transaction.signatures[0])
        encoded = base64.b64encode(bytes(transaction)).decode("ascii")
        self.call(
            "sendTransaction",
            [encoded, {"encoding": "base64", "skipPreflight": False}],
        )
        self.confirm(signature)
        return signature


def save_keypair(name, keypair):
    KEYS_DIR.mkdir(parents=True, exist_ok=True)
    key_path = KEYS_DIR / f"{name}.json"
    key_path.write_text(json.dumps(list(bytes(keypair))), encoding="utf-8")


def load_or_create_keypair(name, registered_public_key=None):
    key_path = KEYS_DIR / f"{name}.json"
    if key_path.exists():
        secret = json.loads(key_path.read_text(encoding="utf-8"))
        if not isinstance(secret, list) or len(secret) != 64:
            raise ValueError(f"Invalid 64-byte secret key in {key_path}")
        keypair = Keypair.from_bytes(bytes(secret))
    else:
        if registered_public_key is not None:
            raise RuntimeError(
                f"Missing {name} keypair for registered wallet "
                f"{registered_public_key}; restore the matching secret file."
            )
        keypair = Keypair()
        save_keypair(name, keypair)
        print(f"[+] Created keypair for {name}: {keypair.pubkey()}")
    if (
        registered_public_key is not None
        and str(keypair.pubkey()) != registered_public_key
    ):
        raise RuntimeError(
            f"{name} keypair does not match registry wallet "
            f"{registered_public_key}; refusing to submit Devnet transactions."
        )
    return keypair


def read_registry(path, label):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Could not read {label}: {path}") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"{label} must contain a JSON object: {path}")
    return value


def load_merchant_payout_wallets():
    registry = read_registry(MERCHANT_REGISTRY_PATH, "Merchant registry")
    payouts = {}
    for merchant_id in MERCHANT_WALLETS:
        identity = registry.get(merchant_id)
        address = identity.get("payout_wallet") if isinstance(identity, dict) else None
        if not isinstance(address, str) or not address:
            raise RuntimeError(
                f"Merchant registry has no payout_wallet for {merchant_id}."
            )
        try:
            Pubkey.from_string(address)
        except ValueError as exc:
            raise RuntimeError(
                f"Merchant registry payout_wallet for {merchant_id} is invalid."
            ) from exc
        payouts[merchant_id] = address
    return payouts


def check_payer_balance(rpc, payer):
    address = payer.pubkey()
    balance = rpc.call("getBalance", [str(address), {"commitment": "confirmed"}])[
        "value"
    ]
    minimum_lamports = int(0.1 * LAMPORTS_PER_SOL)
    if balance < minimum_lamports:
        print(
            "[!] Payer needs at least 0.1 SOL to create the mint and token accounts.\n"
            f"    Payer address: {address}\n"
            "    Fund it at https://faucet.solana.com/ and re-run this script."
        )
        sys.exit(1)
    print(f"[OK] payer has {balance / LAMPORTS_PER_SOL:.3f} SOL")


def print_transaction_explorer(label, signature):
    print(
        f"    {label}: "
        f"https://explorer.solana.com/tx/{signature}?cluster=devnet"
    )


def associated_token_address(owner, mint):
    address, _ = Pubkey.find_program_address(
        [bytes(owner), bytes(TOKEN_PROGRAM_ID), bytes(mint)],
        ASSOCIATED_TOKEN_PROGRAM_ID,
    )
    return address


def create_mint(rpc, payer, mint_keypair):
    rent = rpc.call("getMinimumBalanceForRentExemption", [MINT_SPACE])
    initialize_mint = Instruction(
        TOKEN_PROGRAM_ID,
        bytes([0, DECIMALS]) + bytes(payer.pubkey()) + bytes([0]),
        [
            AccountMeta(mint_keypair.pubkey(), is_signer=False, is_writable=True),
            AccountMeta(RENT_SYSVAR_ID, is_signer=False, is_writable=False),
        ],
    )
    signature = rpc.send(
        [
            create_account(
                CreateAccountParams(
                    from_pubkey=payer.pubkey(),
                    to_pubkey=mint_keypair.pubkey(),
                    lamports=rent,
                    space=MINT_SPACE,
                    owner=TOKEN_PROGRAM_ID,
                )
            ),
            initialize_mint,
        ],
        [payer, mint_keypair],
        payer,
    )
    return mint_keypair.pubkey(), signature


def ensure_token_account(rpc, payer, owner, mint):
    address = associated_token_address(owner, mint)
    account = rpc.call(
        "getAccountInfo",
        [str(address), {"encoding": "base64", "commitment": "confirmed"}],
    )["value"]
    if account is not None:
        return address

    create_ata = Instruction(
        ASSOCIATED_TOKEN_PROGRAM_ID,
        bytes([1]),
        [
            AccountMeta(payer.pubkey(), is_signer=True, is_writable=True),
            AccountMeta(address, is_signer=False, is_writable=True),
            AccountMeta(owner, is_signer=False, is_writable=False),
            AccountMeta(mint, is_signer=False, is_writable=False),
            AccountMeta(SYSTEM_PROGRAM_ID, is_signer=False, is_writable=False),
            AccountMeta(TOKEN_PROGRAM_ID, is_signer=False, is_writable=False),
        ],
    )
    signature = rpc.send([create_ata], [payer], payer)
    print(f"[+] Created tGEL token account for {owner}: {address}")
    print_transaction_explorer("ATA transaction Explorer", signature)
    return address


def token_balance(rpc, token_account):
    result = rpc.call(
        "getTokenAccountBalance",
        [str(token_account), {"commitment": "confirmed"}],
    )
    return int(result["value"]["amount"])


def mint_to(rpc, payer, mint, destination, amount):
    instruction = Instruction(
        TOKEN_PROGRAM_ID,
        bytes([7]) + struct.pack("<Q", amount),
        [
            AccountMeta(mint, is_signer=False, is_writable=True),
            AccountMeta(destination, is_signer=False, is_writable=True),
            AccountMeta(payer.pubkey(), is_signer=True, is_writable=False),
        ],
    )
    return rpc.send([instruction], [payer], payer)


def main():
    print(f"Connecting to Solana Devnet: {RPC_URL}")
    registry = read_registry(REGISTRY_PATH, "Payments registry")
    registered_wallets = registry.get("wallets", {})
    if not isinstance(registered_wallets, dict):
        raise RuntimeError("Payments registry wallets must be a JSON object.")
    if registry.get("tgel_mint"):
        missing_wallets = [
            name for name in WALLET_NAMES if not registered_wallets.get(name)
        ]
        if missing_wallets:
            raise RuntimeError(
                "Existing tGEL registry is missing wallet addresses for "
                f"{', '.join(missing_wallets)}; refusing to reuse its mint."
            )
    wallets = {
        name: load_or_create_keypair(name, registered_wallets.get(name))
        for name in WALLET_NAMES
    }
    merchant_payouts = load_merchant_payout_wallets()

    with httpx.Client(timeout=30) as client:
        rpc = SolanaRPC(client)
        check_payer_balance(rpc, wallets["payer"])

        minting_signature = None
        if registry.get("tgel_mint"):
            mint = Pubkey.from_string(registry["tgel_mint"])
            print(f"[OK] Using existing tGEL mint: {mint}")
        else:
            mint_keypair = load_or_create_keypair("tgel_mint")
            print("[*] Creating tGEL SPL token mint...")
            try:
                mint, mint_creation_signature = create_mint(
                    rpc, wallets["payer"], mint_keypair
                )
            except RuntimeError as exc:
                error = str(exc).lower()
                if "already in use" not in error and "0x0" not in error:
                    raise
                print("[!] Mint address is already in use; generating a fresh mint keypair.")
                mint_keypair = Keypair()
                save_keypair("tgel_mint", mint_keypair)
                mint, mint_creation_signature = create_mint(
                    rpc, wallets["payer"], mint_keypair
                )
            print(f"[+] Created tGEL mint: {mint}")
            print_transaction_explorer("Mint creation transaction Explorer", mint_creation_signature)

        token_accounts = {}
        for name, keypair in wallets.items():
            token_accounts[name] = str(
                ensure_token_account(rpc, wallets["payer"], keypair.pubkey(), mint)
            )
        for merchant_id, wallet_name in MERCHANT_WALLETS.items():
            payout_owner = Pubkey.from_string(merchant_payouts[merchant_id])
            token_accounts[wallet_name] = str(
                ensure_token_account(rpc, wallets["payer"], payout_owner, mint)
            )

        user_ata = Pubkey.from_string(token_accounts["user"])
        current_amount = token_balance(rpc, user_ata)
        target_amount = INITIAL_USER_TGEL * (10**DECIMALS)
        if current_amount < target_amount:
            amount = target_amount - current_amount
            print(f"[*] Minting {amount / (10**DECIMALS):,.6f} tGEL to user...")
            minting_signature = mint_to(
                rpc, wallets["payer"], mint, user_ata, amount
            )
            print(f"[+] Mint transaction: {minting_signature}")
            print_transaction_explorer("Token mint transaction Explorer", minting_signature)
        else:
            print(f"[OK] User already has {current_amount / (10**DECIMALS):,.6f} tGEL")

        registry_data = {
            "cluster": "devnet",
            "tgel_mint": str(mint),
            "decimals": DECIMALS,
            "wallets": {
                name: str(keypair.pubkey()) for name, keypair in wallets.items()
            }
            | {
                wallet_name: merchant_payouts[merchant_id]
                for merchant_id, wallet_name in MERCHANT_WALLETS.items()
            },
            "token_accounts": token_accounts,
            "merchants": {
                "shop_a": {
                    "name": "მაღაზია A (ოფიციალური)",
                    "payout_wallet": merchant_payouts["shop_a"],
                    "payout_token_account": token_accounts["merchant_a"],
                },
                "shop_b": {
                    "name": "მაღაზია B (ფასდაკლება)",
                    "payout_wallet": merchant_payouts["shop_b"],
                    "payout_token_account": token_accounts["merchant_b"],
                },
                "shop_c": {
                    "name": "მაღაზია C (სწრაფი)",
                    "payout_wallet": merchant_payouts["shop_c"],
                    "payout_token_account": token_accounts["merchant_c"],
                },
            },
        }
        REGISTRY_PATH.write_text(
            json.dumps(registry_data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    print("\n[+] Setup complete. Public addresses saved to registry.json.")
    print(f"    Mint Explorer: https://explorer.solana.com/address/{mint}?cluster=devnet")
    if not minting_signature:
        print("    No minting transaction was needed during this run.")


if __name__ == "__main__":
    main()
