# SPDX-License-Identifier: AGPL-3.0-only
"""The TLS context used for public services, made once. bridge.py re-exports every name here."""
from __future__ import annotations

import importlib
import ssl


# Passive lookups go to public services (dns.google, crt.sh, Cert Spotter,
# rdap.org, the Internet Archive, OSV), never to the target. Python 3.13+ turns
# on VERIFY_X509_STRICT, which rejects any chain holding a CA certificate whose
# basicConstraints isn't marked critical. archive.org still serves GoDaddy's old
# cross-signed chain with one, so every archive query failed, while browsers,
# which don't apply that rule, loaded it fine. This context drops only that
# flag: the chain must still reach a trusted root, and hostname and dates are
# still checked. Target-facing tools and the TLS audit keep their own contexts.
_PUBLIC_SOURCE_TLS: ssl.SSLContext | None = None


def _add_public_roots(ctx: ssl.SSLContext) -> bool:
    """Trust the public roots browsers trust, next to the ones this system lists.

    Windows only stores a root once a Windows program has met it, and Python reads the
    stored ones without being able to ask for more. The root behind Apple's push service
    was missing that way, so no lock screen notification could reach an iPhone, while
    every browser on the same PC opened the address. certifi carries the whole list; pip
    has its own copy, for a PC that never installed certifi."""
    for name in ("certifi", "pip._vendor.certifi"):
        try:
            ctx.load_verify_locations(cafile=importlib.import_module(name).where())
            return True
        except Exception:      # not installed, or a copy without its file
            continue
    return False


def _public_source_tls() -> ssl.SSLContext:
    global _PUBLIC_SOURCE_TLS
    if _PUBLIC_SOURCE_TLS is None:
        ctx = ssl.create_default_context()
        ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
        _add_public_roots(ctx)
        _PUBLIC_SOURCE_TLS = ctx
    return _PUBLIC_SOURCE_TLS
