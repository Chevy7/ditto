"""User-facing catalog matches against one immutable reference snapshot."""

from bisect import bisect_right
from collections.abc import Iterable
from datetime import date
from functools import lru_cache
from unicodedata import normalize

from ditto_kernel.reference import InstrumentMasterRow

from ditto_data.reference._snapshot import ReferenceMasterSnapshot

# The first level of GB2312 is ordered by pronunciation. Other characters
# remain searchable by literal name, code or a stored alias.
_BOUNDARIES = tuple(
    ch.encode("gb2312") for ch in "啊芭擦搭蛾发噶哈击喀垃妈拿哦啪期然撒塌挖昔压匝"
)
_INITIALS = "abcdefghjklmnopqrstwxyz"


@lru_cache(maxsize=32768)
def _name_terms(name: str) -> tuple[str, str]:
    text = normalize("NFKC", name).casefold()
    letters: list[str] = []
    for ch in text.replace("银行", "yh").replace("重庆", "cq"):
        if ch.isascii() and ch.isalnum():
            letters.append(ch)
            continue
        encoded = ch.encode("gb2312", errors="ignore")
        if b"\xb0\xa1" <= encoded <= b"\xd7\xf9":
            letters.append(_INITIALS[bisect_right(_BOUNDARIES, encoded) - 1])
    return text, "".join(letters)


def search_master(
    snapshot: ReferenceMasterSnapshot,
    *,
    term: str,
    through: date,
    former_names: Iterable[tuple[int, str]],
    asset_class: str | None,
    exchange: str | None,
    is_active: bool | None,
    instrument_ids: set[int] | None,
) -> list[InstrumentMasterRow]:
    """Rank exact matches before prefixes, then substrings. Break ties by identity."""
    query = normalize("NFKC", term).strip().casefold()
    ranks: dict[int, int] = {}

    def record(iid: int, values: tuple[str, ...], *, former: bool = False) -> None:
        if query in values:
            rank = 1 if former else 0
        elif any(value.startswith(query) for value in values):
            rank = 2
        elif any(query in value for value in values):
            rank = 3
        else:
            return
        ranks[iid] = min(ranks.get(iid, rank), rank)

    for iid, row in snapshot.instruments.items():
        record(
            iid,
            (row.ticker.casefold(), row.vendor_code.casefold(), *_name_terms(row.name)),
        )
    for (_, code), bindings in snapshot.aliases_by_source_code.items():
        for start, _, iid in bindings:
            if start <= through:
                record(iid, (code.casefold(),), former=True)
    for iid, name in former_names:
        record(iid, _name_terms(name), former=True)

    return [
        item
        for iid in sorted(ranks, key=lambda i: (ranks[i], i))
        if (item := snapshot.instruments.get(iid)) is not None
        and (instrument_ids is None or iid in instrument_ids)
        and (asset_class is None or item.asset_class == asset_class)
        and (exchange is None or item.exchange == exchange)
        and (is_active is None or item.is_active == is_active)
    ]
