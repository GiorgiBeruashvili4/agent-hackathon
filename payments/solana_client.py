import asyncio
import base64
import json
import os
from pathlib import Path
from typing import Any

import httpx
from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import Message
from solders.pubkey import Pubkey
from solders.transaction import Transaction


TOKEN_PROGRAM_ID = Pubkey.from_string(
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
)
MEMO_PROGRAM_ID = Pubkey.from_string(
    "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"
)
RPC_URL = os.getenv("SOLANA_RPC_URL", "https://api.devnet.solana.com")
KEYS_DIR = Path(__file__).resolve().parent / ".keys"
MAX_SEND_ATTEMPTS = 3


class SolanaRPCError(RuntimeError):
    pass


class SolanaClient:
    def __init__(self, rpc_url: str = RPC_URL, keys_dir: Path = KEYS_DIR) -> None:
        self.rpc_url = rpc_url
        self.keys_dir = keys_dir
        self._request_id = 0

    def load_keypair(self, name: str) -> Keypair:
        key_path = self.keys_dir / f"{name}.json"
        try:
            secret = json.loads(key_path.read_text(encoding="utf-8"))
            return Keypair.from_bytes(bytes(secret))
        except (OSError, ValueError, TypeError) as exc:
            raise SolanaRPCError(f"Unable to load {name} keypair from {key_path}") from exc

    async def _rpc(self, method: str, params: list[Any]) -> Any:
        self._request_id += 1
        payload = {
            "jsonrpc": "2.0",
            "id": self._request_id,
            "method": method,
            "params": params,
        }
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(self.rpc_url, json=payload)
        response.raise_for_status()
        body = response.json()
        if "error" in body:
            error = body["error"]
            raise SolanaRPCError(f"Solana RPC {method} failed: {error}")
        return body.get("result")

    async def _signature_status(self, signature: str) -> dict[str, Any] | None:
        result = await self._rpc(
            "getSignatureStatuses",
            [[signature], {"searchTransactionHistory": True}],
        )
        values = result.get("value", []) if isinstance(result, dict) else []
        status = values[0] if values else None
        if status and status.get("err") is not None:
            raise SolanaRPCError(
                f"Transaction {signature} failed on-chain: {status['err']}"
            )
        return status

    @staticmethod
    def _is_confirmed(status: dict[str, Any] | None) -> bool:
        return bool(
            status
            and status.get("confirmationStatus") in {"confirmed", "finalized"}
        )

    async def _block_height(self) -> int:
        result = await self._rpc("getBlockHeight", [{"commitment": "confirmed"}])
        return int(result)

    async def _await_confirmation(
        self, signature: str, last_valid_block_height: int
    ) -> bool:
        while True:
            status = await self._signature_status(signature)
            if self._is_confirmed(status):
                return True
            if await self._block_height() > last_valid_block_height:
                # Check once more after expiry before permitting a fresh signature.
                status = await self._signature_status(signature)
                if self._is_confirmed(status):
                    return True
                if status is not None:
                    raise SolanaRPCError(
                        f"Transaction {signature} is still observed but not confirmed; "
                        "refusing to submit a duplicate transfer"
                    )
                return False
            await asyncio.sleep(0.5)

    async def _submit(self, instructions: list[Instruction], signers: list[Keypair]) -> str:
        payer = self.load_keypair("payer")
        for attempt in range(MAX_SEND_ATTEMPTS):
            blockhash_result = await self._rpc(
                "getLatestBlockhash", [{"commitment": "confirmed"}]
            )
            value = blockhash_result["value"]
            blockhash = Hash.from_string(value["blockhash"])
            last_valid_block_height = int(value["lastValidBlockHeight"])
            message = Message.new_with_blockhash(
                instructions, payer.pubkey(), blockhash
            )
            transaction = Transaction.new_unsigned(message)
            transaction.sign([payer, *signers], blockhash)
            local_signature = str(transaction.signatures[0])
            encoded_transaction = base64.b64encode(bytes(transaction)).decode("ascii")

            try:
                await self._rpc(
                    "sendTransaction",
                    [encoded_transaction, {"encoding": "base64", "skipPreflight": False}],
                )
            except (httpx.TimeoutException, httpx.TransportError):
                # A timed-out send is ambiguous. Do not create a new signature until
                # this exact transaction is confirmed or its blockhash has expired.
                if await self._await_confirmation(
                    local_signature, last_valid_block_height
                ):
                    return local_signature
                if attempt + 1 == MAX_SEND_ATTEMPTS:
                    raise SolanaRPCError(
                        "Transaction send timed out and expired after status checks"
                    )
                continue
            except SolanaRPCError as exc:
                if "blockhash" not in str(exc).lower():
                    raise
                status = await self._signature_status(local_signature)
                if self._is_confirmed(status):
                    return local_signature
                if status is not None:
                    raise SolanaRPCError(
                        f"Transaction {local_signature} is still observed but not "
                        "confirmed; refusing to submit a duplicate transfer"
                    ) from exc
                if attempt + 1 == MAX_SEND_ATTEMPTS:
                    raise
                continue

            if await self._await_confirmation(local_signature, last_valid_block_height):
                return local_signature
            if attempt + 1 == MAX_SEND_ATTEMPTS:
                raise SolanaRPCError("Transaction expired before confirmation")

        raise SolanaRPCError("Transaction could not be confirmed")

    async def transfer_checked(
        self,
        source: str,
        destination: str,
        mint: str,
        owner_name: str,
        amount_raw: int,
        decimals: int,
        memo: str,
    ) -> dict[str, str]:
        owner = self.load_keypair(owner_name)
        instruction = Instruction(
            TOKEN_PROGRAM_ID,
            bytes([12]) + amount_raw.to_bytes(8, "little") + bytes([decimals]),
            [
                AccountMeta(Pubkey.from_string(source), is_signer=False, is_writable=True),
                AccountMeta(Pubkey.from_string(mint), is_signer=False, is_writable=False),
                AccountMeta(
                    Pubkey.from_string(destination),
                    is_signer=False,
                    is_writable=True,
                ),
                AccountMeta(owner.pubkey(), is_signer=True, is_writable=False),
            ],
        )
        memo_instruction = Instruction(
            MEMO_PROGRAM_ID, memo.encode("utf-8"), []
        )
        signature = await self._submit(
            [instruction, memo_instruction], [owner]
        )
        return self._transaction_response(signature)

    async def write_memo(self, memo: str) -> dict[str, str]:
        memo_instruction = Instruction(MEMO_PROGRAM_ID, memo.encode("utf-8"), [])
        signature = await self._submit([memo_instruction], [])
        return self._transaction_response(signature)

    @staticmethod
    def _transaction_response(signature: str) -> dict[str, str]:
        return {
            "status": "ok",
            "signature": signature,
            "explorer_url": (
                f"https://explorer.solana.com/tx/{signature}?cluster=devnet"
            ),
        }

    async def verify_transaction(self, signature: str) -> dict[str, Any]:
        result = await self._rpc(
            "getTransaction",
            [
                signature,
                {
                    "encoding": "jsonParsed",
                    "commitment": "confirmed",
                    "maxSupportedTransactionVersion": 0,
                },
            ],
        )
        if result is None:
            raise SolanaRPCError("Transaction was not found on Devnet")

        status_result = await self._rpc(
            "getSignatureStatuses",
            [[signature], {"searchTransactionHistory": True}],
        )
        status_values = (
            status_result.get("value", [])
            if isinstance(status_result, dict)
            else []
        )
        signature_status = status_values[0] if status_values else None
        if signature_status and signature_status.get("err") is not None:
            raise SolanaRPCError(
                f"Transaction {signature} failed on-chain: {signature_status['err']}"
            )

        meta = result.get("meta") or {}
        message = result.get("transaction", {}).get("message", {})
        account_keys = message.get("accountKeys", [])
        pre_balances = meta.get("preTokenBalances", [])
        post_balances = meta.get("postTokenBalances", [])
        before = {item["accountIndex"]: item for item in pre_balances}
        after = {item["accountIndex"]: item for item in post_balances}
        deltas: list[dict[str, Any]] = []
        recipients: list[str] = []
        for account_index in sorted(set(before) | set(after)):
            previous = before.get(account_index, {})
            current = after.get(account_index, {})
            previous_amount = int(
                previous.get("uiTokenAmount", {}).get("amount", "0")
            )
            current_amount = int(current.get("uiTokenAmount", {}).get("amount", "0"))
            account_key = (
                account_keys[account_index].get("pubkey")
                if account_index < len(account_keys)
                else None
            )
            delta = current_amount - previous_amount
            deltas.append(
                {
                    "token_account": account_key,
                    "mint": current.get("mint") or previous.get("mint"),
                    "delta_raw": delta,
                }
            )
            if delta > 0 and account_key:
                recipients.append(account_key)

        memos = [
            text
            for instruction in message.get("instructions", [])
            if (text := self._memo_text(instruction)) is not None
        ]
        return {
            "signature": signature,
            "confirmation_status": (
                signature_status.get("confirmationStatus")
                if signature_status
                else result.get("confirmationStatus", "confirmed")
            ),
            "slot": result.get("slot"),
            "pre_token_balances": pre_balances,
            "post_token_balances": post_balances,
            "token_balance_deltas": deltas,
            "recipient_token_account": recipients[0] if recipients else None,
            "memo_text": memos[0] if memos else None,
        }

    @staticmethod
    def _memo_text(instruction: dict[str, Any]) -> str | None:
        parsed = instruction.get("parsed")
        if isinstance(parsed, str):
            return parsed
        if isinstance(parsed, dict):
            for key in ("memo", "info"):
                value = parsed.get(key)
                if isinstance(value, str):
                    return value
        encoded = instruction.get("data")
        if not isinstance(encoded, str):
            return None
        alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
        number = 0
        try:
            for char in encoded:
                number = number * 58 + alphabet.index(char)
        except ValueError:
            return None
        raw = number.to_bytes((number.bit_length() + 7) // 8, "big")
        leading_zeroes = len(encoded) - len(encoded.lstrip("1"))
        try:
            return (b"\0" * leading_zeroes + raw).decode("utf-8")
        except UnicodeDecodeError:
            return None
