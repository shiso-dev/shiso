"""Sign and verify an agent release (decision 0034). Standard library plus `cryptography`.

sign_release.py keygen --private-out PATH [--public-out PATH]
    make a key pair; the private key (Base64 of the 32-byte seed) goes to PATH, mode 0600, and is
    never printed. Prints the public key (Base64 of the 32 raw bytes).
sign_release.py sign MANIFEST [--key-env VAR | --key-file PATH] [--out SIG] [--skip-if-empty]
    Ed25519 over the raw bytes of MANIFEST; SIG (default MANIFEST.sig) is the Base64 of the
    64-byte signature. The key never appears in any output. With --skip-if-empty an unset or
    empty VAR is "skipped", exit 0 (CI without the secret); otherwise it is an error.
sign_release.py verify MANIFEST SIG PUBLIC_KEY_FILE
    exit 0 if SIG verifies MANIFEST under a key in PUBLIC_KEY_FILE, else 1. The file holds one key,
    or two (the current key and the offline spare, one per line; three is an error).
"""

import argparse
import base64
import os
import stat
import sys
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "platform"))
from fleet.agents.release_keys import release_key_file_text  # noqa: E402  the one key parse rule


def public_b64(key: Ed25519PrivateKey) -> str:
    return base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


def load_private(text: str) -> Ed25519PrivateKey:
    try:
        seed = base64.b64decode(text.strip(), validate=True)
        return Ed25519PrivateKey.from_private_bytes(seed)
    except ValueError:
        sys.exit("sign_release: the signing key is not the Base64 of a 32-byte Ed25519 seed")


def keygen(args: argparse.Namespace) -> int:
    key = Ed25519PrivateKey.generate()
    seed = key.private_bytes_raw()
    fd = os.open(args.private_out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(base64.b64encode(seed).decode() + "\n")
    if args.public_out:
        Path(args.public_out).write_text(public_b64(key) + "\n")
    print(public_b64(key))
    return 0


def sign(args: argparse.Namespace) -> int:
    if args.key_env:
        text = os.environ.get(args.key_env, "").strip()
        if not text:
            if args.skip_if_empty:
                print(f"sign_release: ${args.key_env} is empty; not signing (skipped)")
                return 0
            sys.exit(f"sign_release: ${args.key_env} is empty")
    elif args.key_file:
        path = Path(args.key_file)
        if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
            sys.exit(f"sign_release: {path} is accessible to group or others; use chmod 600")
        text = path.read_text()
    else:
        sys.exit("sign_release: give --key-env or --key-file")
    manifest = Path(args.manifest).read_bytes()
    signature = load_private(text).sign(manifest)
    out = Path(args.out or f"{args.manifest}.sig")
    out.write_text(base64.b64encode(signature).decode() + "\n")
    print(f"sign_release: wrote {out} ({len(signature)}-byte signature over {len(manifest)} bytes)")
    return 0


def verify(args: argparse.Namespace) -> int:
    try:
        text = release_key_file_text(Path(args.public_key).read_text())
        if text is None:
            raise ValueError("the key file must hold one or two release public keys")
        keys = [Ed25519PublicKey.from_public_bytes(base64.b64decode(w)) for w in text.split(",")]
        sig = base64.b64decode(Path(args.sig).read_text().strip(), validate=True)
        manifest = Path(args.manifest).read_bytes()
        for key in keys:
            try:
                key.verify(sig, manifest)
                break
            except InvalidSignature:
                continue
        else:
            raise InvalidSignature
    except (InvalidSignature, ValueError) as exc:
        print(f"sign_release: does not verify ({type(exc).__name__})", file=sys.stderr)
        return 1
    print("sign_release: signature verifies")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    k = sub.add_parser("keygen")
    k.add_argument("--private-out", required=True)
    k.add_argument("--public-out")
    k.set_defaults(run=keygen)
    s = sub.add_parser("sign")
    s.add_argument("manifest")
    s.add_argument("--key-env")
    s.add_argument("--key-file")
    s.add_argument("--out")
    s.add_argument("--skip-if-empty", action="store_true")
    s.set_defaults(run=sign)
    v = sub.add_parser("verify")
    v.add_argument("manifest")
    v.add_argument("sig")
    v.add_argument("public_key")
    v.set_defaults(run=verify)
    args = parser.parse_args()
    return int(args.run(args))


if __name__ == "__main__":
    sys.exit(main())
