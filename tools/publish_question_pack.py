"""Create a Windows-protected publisher key or sign a reviewed question pack."""
from __future__ import annotations

import argparse
import base64
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    import win32crypt

    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["init-key", "sign"])
    parser.add_argument("--pack", type=Path)
    args = parser.parse_args()
    key_path = Path(os.environ["LOCALAPPDATA"]) / "DigitalWellbeing" / "pack-signing" / "publisher.dpapi"
    if args.command == "init-key":
        key_path.parent.mkdir(parents=True, exist_ok=True)
        key = Ed25519PrivateKey.generate()
        raw = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                serialization.NoEncryption())
        protected = win32crypt.CryptProtectData(raw, "Digital Wellbeing pack key", None, None, None, 0)
        with key_path.open("xb") as f:
            f.write(protected)
        public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        with (ROOT / "pack-public-key.txt").open("x", encoding="ascii") as f:
            f.write(base64.b64encode(public).decode() + "\n")
        print(f"Publisher key protected for this Windows account at {key_path}")
        return
    if not args.pack:
        parser.error("sign requires --pack")
    raw = win32crypt.CryptUnprotectData(key_path.read_bytes(), None, None, None, 0)[1]
    key = Ed25519PrivateKey.from_private_bytes(raw)
    payload = args.pack.read_bytes()
    signature = key.sign(payload)
    import question_sources

    question_sources.validate_pack(payload, signature)
    args.pack.with_name(args.pack.name + ".sig").write_bytes(signature)
    print("Pack validated and signed.")


if __name__ == "__main__":
    main()
