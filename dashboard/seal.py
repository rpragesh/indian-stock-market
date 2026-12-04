#!/usr/bin/env python3
"""Seal data.json for the Vercel build: gzip, then AES-256-CBC (openssl, PBKDF2) into dashboard/data.enc.

The repo is public, so the paper-trading data goes in only encrypted. The key lives
outside the repo (a file you keep private) and in the Vercel project's sensitive
DASH_KEY env var; vercel-build.js decrypts it at build time.

    NSE_DIR=/path/to/nse python3 dashboard/build.py --full-days 0
    python3 dashboard/seal.py --key-file /path/to/dash-key
    python3 dashboard/seal.py --key-file /path/to/dash-key --check   # decrypts and compares
"""

import argparse
import gzip
import hashlib
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ITER = 200000


def seal(src, out, key_file):
    with open(src, "rb") as fh:
        raw = fh.read()
    packed = gzip.compress(raw, mtime=0)
    enc = subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-md", "sha256", "-iter", str(ITER), "-salt",
                          "-pass", "file:" + key_file], input=packed, capture_output=True, check=True).stdout
    with open(out, "wb") as fh:
        fh.write(enc)
    return hashlib.sha256(raw).hexdigest()[:16], len(enc)


def unseal(path, key_file):
    with open(path, "rb") as fh:
        enc = fh.read()
    dec = subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-md", "sha256", "-iter", str(ITER),
                          "-pass", "file:" + key_file], input=enc, capture_output=True, check=True).stdout
    return gzip.decompress(dec)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--key-file", required=True)
    ap.add_argument("--src", default=os.path.join(HERE, "public", "data.json"))
    ap.add_argument("--out", default=os.path.join(HERE, "data.enc"))
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    if a.check:
        with open(a.src, "rb") as fh:
            ok = unseal(a.out, a.key_file) == fh.read()
        print("data.enc matches %s" % a.src if ok else "data.enc does NOT match %s" % a.src)
        return 0 if ok else 1
    h, n = seal(a.src, a.out, a.key_file)
    print("%s: %d bytes, data sha256 %s" % (a.out, n, h))
    return 0


if __name__ == "__main__":
    sys.exit(main())
