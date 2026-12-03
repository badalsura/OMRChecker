#!/usr/bin/env python3
"""
Hand your license signing key to the cloud License Issuer, on your own PC.

Opens your (usually passphrase-protected) private_key.pem, removes the
passphrase in memory, and writes the plain PKCS#8 key to standard output so it
can be piped straight into Cloudflare without ever being saved to disk:

    python tools/license_cloud/export_key.py C:\\path\\private_key.pem ^
        | npx wrangler secret put LICENSE_PRIVATE_KEY

(run the second line from the tools/license_cloud folder, or add
--cwd tools/license_cloud to the wrangler command).

It also prints the public key fingerprint to the screen. The issuer page shows
the same fingerprint once the key is uploaded, so you can see they match. With
--public it also checks the key against the app's public_key.pem.

Refuses to print the key to a terminal: stdout must be a pipe.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def spki_fingerprint(public_key) -> str:
    der = public_key.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return hashlib.sha256(der).hexdigest()


def load_key(path: Path, passphrase: str | None):
    data = path.read_bytes()
    try:
        key = serialization.load_pem_private_key(data, password=None)
    except TypeError:
        if passphrase is None:
            passphrase = getpass.getpass("Passphrase for the private key: ")
        key = serialization.load_pem_private_key(data, password=passphrase.encode("utf-8"))
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("That is not an RSA private key")
    return key


def plain_pkcs8(key) -> bytes:
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("private_key", type=Path, help="your private_key.pem")
    parser.add_argument("--public", type=Path, help="the app's public_key.pem, to check they are a pair")
    parser.add_argument("--fingerprint-only", action="store_true", help="print the fingerprint and stop")
    args = parser.parse_args(argv)

    try:
        key = load_key(args.private_key, None)
    except FileNotFoundError:
        print(f"No such file: {args.private_key}", file=sys.stderr)
        return 2
    except ValueError as error:
        print(f"Could not open the key: {error} (wrong passphrase?)", file=sys.stderr)
        return 2

    fingerprint = spki_fingerprint(key.public_key())
    print(f"Public key fingerprint: {fingerprint}", file=sys.stderr)

    if args.public:
        app_key = serialization.load_pem_public_key(args.public.read_bytes())
        if spki_fingerprint(app_key) != fingerprint:
            print("STOP: this private key does NOT match that public key. Licenses would not verify.", file=sys.stderr)
            return 3
        print("Matches the app's public key.", file=sys.stderr)

    if args.fingerprint_only:
        return 0
    if sys.stdout.isatty():
        print(
            "Not printing the key to the screen. Pipe it into wrangler:\n"
            "  python export_key.py private_key.pem | npx wrangler secret put LICENSE_PRIVATE_KEY",
            file=sys.stderr,
        )
        return 4
    sys.stdout.write(plain_pkcs8(key).decode("ascii"))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
