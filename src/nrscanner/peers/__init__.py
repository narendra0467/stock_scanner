"""Ticker resolution and competitor discovery. These talk to Yahoo, always through the provider.

Public interface:

    resolve_query(query, provider)        -> Resolution               (raises ScanFailure)
    suggest(query, provider)              -> list[SymbolSuggestion]   (autocomplete; never raises)
    discover_peers(company, provider, n)  -> (list[PeerSelection], note)   (never raises)
"""

from nrscanner.peers.discover import discover_peers
from nrscanner.peers.resolve import resolve_query, suggest

__all__ = ["resolve_query", "suggest", "discover_peers"]
