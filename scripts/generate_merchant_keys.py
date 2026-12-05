"""Generate local merchant Ed25519 keys without displaying private seeds."""

from __future__ import annotations

import base64
import json
import os
import tempfile
from pathlib import Path

from nacl.signing import SigningKey

MERCHANTS = {
    "shop_a": "MERCHANT_SHOP_A_PRIVATE_KEY_BASE64",
    "shop_b": "MERCHANT_SHOP_B_PRIVATE_KEY_BASE64",
    "shop_c": "MERCHANT_SHOP_C_PRIVATE_KEY_BASE64",
}


def _stage(path: Path, contents: bytes) -> Path:
    descriptor, name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _commit_files(updates: dict[Path, bytes]) -> None:
    originals = {
        path: path.read_bytes() if path.exists() else None for path in updates
    }
    staged: dict[Path, Path] = {}
    backups: dict[Path, Path] = {}
    committed: list[Path] = []
    try:
        for path, contents in updates.items():
            staged[path] = _stage(path, contents)
            original = originals[path]
            if original is not None:
                backups[path] = _stage(path, original)

        for path in updates:
            _replace(staged[path], path)
            committed.append(path)
    except BaseException as error:
        rollback_errors: list[OSError] = []
        for path in reversed(committed):
            try:
                backup = backups.pop(path, None)
                if backup is None:
                    path.unlink(missing_ok=True)
                else:
                    _replace(backup, path)
            except OSError as rollback_error:
                rollback_errors.append(rollback_error)
        if rollback_errors:
            raise RuntimeError(
                "Key file update failed and rollback was incomplete."
            ) from error
        raise
    finally:
        for temporary in (*staged.values(), *backups.values()):
            temporary.unlink(missing_ok=True)


_replace = os.replace


def _updated_env(contents: str, values: dict[str, str]) -> str:
    lines = contents.splitlines()
    updated: list[str] = []
    written: set[str] = set()
    for line in lines:
        key, separator, _ = line.partition("=")
        if separator and key in values:
            if key not in written:
                updated.append(f"{key}={values[key]}")
                written.add(key)
        else:
            updated.append(line)
    for key, value in values.items():
        if key not in written:
            updated.append(f"{key}={value}")
    return "\n".join(updated) + "\n"


def generate_merchant_keys(registry_path: Path, env_path: Path) -> None:
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    env_values: dict[str, str] = {}

    for merchant_id, env_name in MERCHANTS.items():
        if merchant_id not in registry:
            raise ValueError(f"Merchant registry is missing {merchant_id}.")
        key = SigningKey.generate()
        env_values[env_name] = base64.b64encode(bytes(key)).decode("ascii")
        registry[merchant_id]["public_key"] = base64.b64encode(
            bytes(key.verify_key)
        ).decode("ascii")

    existing_env = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    updates = {
        env_path: _updated_env(existing_env, env_values).encode("utf-8"),
        registry_path: (
            json.dumps(registry, indent=2, ensure_ascii=False) + "\n"
        ).encode("utf-8"),
    }
    _commit_files(updates)


def main() -> None:
    project_root = Path(__file__).resolve().parents[1]
    generate_merchant_keys(
        project_root / "merchant" / "data" / "registry.json",
        project_root / ".env",
    )
    print("Generated merchant keys and updated the local registry and .env.")


if __name__ == "__main__":
    main()
