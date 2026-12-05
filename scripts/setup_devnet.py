import json
import os
import time
from pathlib import Path
from dotenv import load_dotenv

from solana.rpc.api import Client
from solana.rpc.commitment import Confirmed
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from spl.token.client import Token
from spl.token.constants import TOKEN_PROGRAM_ID

load_dotenv()

RPC_URL = os.getenv("SOLANA_RPC_URL", "https://api.devnet.solana.com")
KEYS_DIR = Path("payments/.keys")
REGISTRY_PATH = Path("registry.json")
WALLET_NAMES = ["payer", "user", "escrow", "merchant_a", "merchant_b", "merchant_c"]
DECIMALS = 6
INITIAL_USER_TGEL = 10_000


def load_or_create_keypair(name: str) -> Keypair:
    KEYS_DIR.mkdir(parents=True, exist_ok=True)
    key_file = KEYS_DIR / f"{name}.json"
    if key_file.exists():
        secret = json.loads(key_file.read_text(encoding="utf-8"))
        return Keypair.from_bytes(bytes(secret))
    kp = Keypair()
    key_file.write_text(json.dumps(list(bytes(kp))), encoding="utf-8")
    print(f"[+] Created new keypair for '{name}': {kp.pubkey()}")
    return kp


def ensure_sol_balance(client: Client, name: str, pubkey: Pubkey, min_sol: float = 0.2):
    resp = client.get_balance(pubkey, commitment=Confirmed)
    sol = resp.value / 1_000_000_000
    if sol >= min_sol:
        print(f"[OK] {name} already has {sol:.3f} SOL")
        return

    print(f"[*] Requesting Devnet SOL airdrop for '{name}' ({pubkey})...")
    for attempt in range(1, 4):
        try:
            sig_resp = client.request_airdrop(pubkey, 1_000_000_000, commitment=Confirmed)
            client.confirm_transaction(sig_resp.value, commitment=Confirmed)
            print(f"[+] Airdrop succeeded for '{name}'!")
            return
        except Exception as e:
            print(f"[!] Airdrop attempt {attempt} failed for '{name}': {e}")
            time.sleep(2)

    print(
        f"\n⚠️  RATE LIMITED on '{name}'. Please manually request Devnet SOL at:\n"
        f"    https://faucet.solana.com/\n"
        f"    Address: {pubkey}\n"
        f"    Then re-run: python scripts/setup_devnet.py\n"
    )
    raise SystemExit(1)


def main():
    print(f"Connecting to Solana Devnet: {RPC_URL}")
    client = Client(RPC_URL)

    # 1. Create or load wallets
    wallets = {name: load_or_create_keypair(name) for name in WALLET_NAMES}

    # 2. Ensure payer and user have SOL for fees/rent
    ensure_sol_balance(client, "payer", wallets["payer"].pubkey(), min_sol=0.5)
    ensure_sol_balance(client, "user", wallets["user"].pubkey(), min_sol=0.05)

    # Load existing registry if present (for idempotency)
    registry = {}
    if REGISTRY_PATH.exists():
        registry = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))

    # 3. Create tGEL SPL Token Mint if not already created
    if "tgel_mint" in registry:
        mint_pubkey = Pubkey.from_string(registry["tgel_mint"])
        token = Token(
            conn=client,
            pubkey=mint_pubkey,
            program_id=TOKEN_PROGRAM_ID,
            payer=wallets["payer"],
        )
        print(f"[OK] Using existing tGEL mint: {mint_pubkey}")
    else:
        print("[*] Creating new 'tGEL' SPL token mint...")
        token = Token.create_mint(
            conn=client,
            payer=wallets["payer"],
            mint_authority=wallets["payer"].pubkey(),
            decimals=DECIMALS,
            program_id=TOKEN_PROGRAM_ID,
        )
        mint_pubkey = token.pubkey
        print(f"[+] Created tGEL mint: {mint_pubkey}")
        print(f"    Explorer: https://explorer.solana.com/address/{mint_pubkey}?cluster=devnet")

    # 4. Create Associated Token Accounts (ATAs) for all wallets
    atas = registry.get("token_accounts", {})
    for name, kp in wallets.items():
        if name in atas:
            print(f"[OK] Token account exists for '{name}': {atas[name]}")
            continue
        ata = token.create_associated_token_account(kp.pubkey())
        atas[name] = str(ata)
        print(f"[+] Created tGEL token account for '{name}': {ata}")

    # 5. Mint 10,000 tGEL to 'user' if balance is 0
    user_ata = Pubkey.from_string(atas["user"])
    bal_resp = token.get_balance(user_ata, commitment=Confirmed)
    current_amount = int(bal_resp.value.amount)
    target_amount = INITIAL_USER_TGEL * (10**DECIMALS)

    if current_amount < target_amount:
        to_mint = target_amount - current_amount
        print(f"[*] Minting {to_mint / (10**DECIMALS)} tGEL to 'user'...")
        tx_sig = token.mint_to(
            dest=user_ata,
            mint_authority=wallets["payer"],
            amount=to_mint,
            opts=None,
        )
        print(f"[+] Minted! Explorer: https://explorer.solana.com/tx/{tx_sig.value}?cluster=devnet")
    else:
        print(f"[OK] 'user' already has {current_amount / (10**DECIMALS)} tGEL")

    # 6. Save public registry.json (safe to commit to Git)
    registry_data = {
        "cluster": "devnet",
        "tgel_mint": str(mint_pubkey),
        "decimals": DECIMALS,
        "wallets": {name: str(kp.pubkey()) for name, kp in wallets.items()},
        "token_accounts": atas,
        "merchants": {
            "shop_a": {
                "name": "მაღაზია A (ოფიციალური)",
                "payout_wallet": str(wallets["merchant_a"].pubkey()),
                "payout_token_account": atas["merchant_a"],
            },
            "shop_b": {
                "name": "მაღაზია B (ფასდაკლება)",
                "payout_wallet": str(wallets["merchant_b"].pubkey()),
                "payout_token_account": atas["merchant_b"],
            },
            "shop_c": {
                "name": "მაღაზია C (სწრაფი)",
                "payout_wallet": str(wallets["merchant_c"].pubkey()),
                "payout_token_account": atas["merchant_c"],
            },
        },
    }
    REGISTRY_PATH.write_text(json.dumps(registry_data, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\n✅ Setup complete! Public addresses saved to registry.json.")


if __name__ == "__main__":
    main()