"""The one exception a scan is allowed to fail with. Everything else is a bug (HTTP 500)."""

from __future__ import annotations

from typing import Optional, Sequence

from nrscanner.models import ScanError, SymbolSuggestion

# code -> HTTP status
HTTP_STATUS = {
    "not_found": 404,            # Yahoo does not know the symbol / nothing matched the name
    "not_equity": 422,           # ETF, fund, crypto, CDR, preferred share ...
    "unsupported_market": 422,   # listed outside the US and Canada
    "data_unavailable": 502,     # Yahoo is unreachable / throttling / returned nothing usable
    "internal": 500,
}


class ScanFailure(Exception):
    """A scan cannot be produced for a reason the user can act on."""

    def __init__(self, code: str, message: str, query: str = "",
                 suggestions: Optional[Sequence[SymbolSuggestion]] = None, fund_symbol: Optional[str] = None):
        super().__init__(message)
        if code not in HTTP_STATUS:
            raise ValueError(f"unknown ScanFailure code {code!r}")
        self.code = code
        self.message = message
        self.query = query
        self.suggestions = list(suggestions or [])
        self.fund_symbol = fund_symbol      # set when the query is an ETF: callers run the fund check instead

    @property
    def status(self) -> int:
        return HTTP_STATUS[self.code]

    def to_model(self) -> ScanError:
        return ScanError(code=self.code, message=self.message, query=self.query, suggestions=self.suggestions)
