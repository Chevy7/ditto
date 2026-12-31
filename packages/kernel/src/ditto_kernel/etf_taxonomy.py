"""
Single authoritative A-share & cross-border ETF category taxonomy.

Zero I/O, zero third-party dependencies — shared across ``kernel``, ``data``,
``execution``, ``features``, ``backtest``, and ``application`` so trading
microstructure rules, backtest fee/board classification, and market dashboard
groupings all derive from one pure-stdlib source.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

__all__ = [
    "CANONICAL_ETF_ASSET_CLASSES",
    "DEFAULT_QDII_NAV_LAG_DAYS",
    "ETF_TRADING_CATEGORIES",
    "ETFAssetClassGroup",
    "ETFCategory",
    "ETFMasterEligibility",
    "ETFRuleClassification",
    "ETFTradingCategory",
    "classify_etf_record",
    "etf_board_segment_label",
    "evaluate_etf_master_eligibility",
    "evaluate_orphan_etf_eligibility",
    "is_lof_instrument",
    "is_t0_etf_category",
    "resolve_etf_asset_class_group",
    "resolve_etf_board_segment",
    "resolve_etf_trading_category",
]

DEFAULT_QDII_NAV_LAG_DAYS: Final[int] = 2

type ETFCategory = Literal[
    "broad_equity",
    "sector_theme",
    "dividend",
    "bond",
    "gold_commodity",
    "cross_border_qdii",
    "hk_connect",
    "money_market",
]

type ETFTradingCategory = Literal[
    "equity",
    "bond",
    "gold",
    "cross_border",
    "money",
    "commodity_futures",
]

type ETFAssetClassGroup = Literal[
    "broad_index",
    "sector_theme",
    "dividend",
    "bond",
    "gold_commodity",
    "cross_border_qdii",
]

CANONICAL_ETF_ASSET_CLASSES: Final[tuple[ETFAssetClassGroup, ...]] = (
    "broad_index",
    "sector_theme",
    "dividend",
    "bond",
    "gold_commodity",
    "cross_border_qdii",
)

ETF_TRADING_CATEGORIES: Final[frozenset[str]] = frozenset(
    {
        "equity",
        "bond",
        "gold",
        "cross_border",
        "money",
        "commodity_futures",
    }
)

_T0_ETF_CATEGORY_ALIASES: Final[frozenset[str]] = frozenset(
    {
        "qdii",
        "cross_border",
        "cross_border_etf",
        "cross_border_qdii",
        "hk_connect",
        "gold",
        "gold_etf",
        "gold_commodity",
        "bond",
        "bond_etf",
        "money",
        "money_etf",
        "money_market",
        "commodity",
        "commodity_etf",
        "commodity_futures",
        "commodity_futures_etf",
    }
)

_ETF_BOARD_SEGMENT_ALIASES: Final[dict[str, str]] = {
    "broad_index": "equity_etf",
    "broad_equity": "equity_etf",
    "sector_theme": "equity_etf",
    "dividend": "equity_etf",
    "equity": "equity_etf",
    "sector": "equity_etf",
    "theme": "equity_etf",
    "strategy": "equity_etf",
    "bond": "bond_etf",
    "gold": "gold_etf",
    "gold_commodity": "gold_etf",
    "cross_border": "cross_border_etf",
    "cross_border_qdii": "cross_border_etf",
    "hk_connect": "cross_border_etf",
    "qdii": "cross_border_etf",
    "money": "money_etf",
    "money_market": "money_etf",
    "commodity": "commodity_futures_etf",
    "commodity_etf": "commodity_futures_etf",
    "commodity_futures": "commodity_futures_etf",
}

_ETF_TRADING_CATEGORY_BY_SEGMENT: Final[dict[str, ETFTradingCategory]] = {
    "equity_etf": "equity",
    "bond_etf": "bond",
    "gold_etf": "gold",
    "cross_border_etf": "cross_border",
    "money_etf": "money",
    "commodity_futures_etf": "commodity_futures",
}

_ETF_BOARD_SEGMENT_LABELS: Final[dict[str, str]] = {
    "equity_etf": "股票 ETF",
    "bond_etf": "债券 ETF",
    "gold_etf": "黄金 ETF",
    "cross_border_etf": "跨境 ETF",
    "money_etf": "货币 ETF",
    "commodity_futures_etf": "商品期货 ETF",
}

_ETF_ASSET_GROUP_ALIASES: Final[dict[str, ETFAssetClassGroup]] = {
    "broad_index": "broad_index",
    "broad_equity": "broad_index",
    "equity_broad": "broad_index",
    "a股宽基": "broad_index",
    "sector_theme": "sector_theme",
    "dividend": "dividend",
    "bond": "bond",
    "bond_etf": "bond",
    "money_market": "bond",
    "money": "bond",
    "money_etf": "bond",
    "gold_commodity": "gold_commodity",
    "gold": "gold_commodity",
    "gold_etf": "gold_commodity",
    "commodity": "gold_commodity",
    "commodity_etf": "gold_commodity",
    "commodity_futures": "gold_commodity",
    "commodity_futures_etf": "gold_commodity",
    "cross_border_qdii": "cross_border_qdii",
    "cross_border": "cross_border_qdii",
    "cross_border_etf": "cross_border_qdii",
    "qdii": "cross_border_qdii",
    "hk_connect": "cross_border_qdii",
    "跨境股票": "cross_border_qdii",
}

_MONEY_MARKET_KEYWORDS = (
    "货币",
    "添益",
    "快线",
    "现金添益",
    "现金宝",
    "理财",
    "保证金",
    "银华日利",
)
_GOLD_EQUITY_EXCLUSIONS = ("黄金股", "黄金产业", "黄金采掘", "黄金矿")
_BOND_KEYWORDS = (
    "国债",
    "政金债",
    "城投债",
    "信用债",
    "可转债",
    "转债",
    "公司债",
    "债券",
    "短融",
    "利率债",
    "十年债",
    "五年债",
)
_GOLD_COMMODITY_KEYWORDS = (
    "黄金",
    "豆粕",
    "有色期货",
    "能源化工",
    "商品",
    "白银",
    "原油",
    "上海金",
    "AU99",
)
_QDII_KEYWORDS = (
    "QDII",
    "纳斯达克",
    "纳指",
    "标普",
    "道琼斯",
    "日经",
    "德国",
    "法国",
    "印度",
    "沙特",
    "东南亚",
    "海外",
    "美国",
    "亚太",
    "全球",
    "中概",
)
_HK_KEYWORDS = ("恒生", "港股", "香港", "H股", "红筹", "港科")
_DIVIDEND_KEYWORDS = ("红利", "高股息", "现金流")
_BROAD_KEYWORDS = (
    "沪深300",
    "中证500",
    "中证1000",
    "中证2000",
    "中证A50",
    "中证A500",
    "上证50",
    "上证180",
    "上证指数",
    "深证100",
    "深证成指",
    "创业板",
    "科创50",
    "科创100",
    "科创200",
    "双创50",
    "北证50",
    "MSCI中国",
    "富时A50",
    "央企",
)
_TWENTY_PCT_KEYWORDS = ("创业板", "科创", "双创")
_TWENTY_PCT_INDEX_PREFIXES = (
    "399006",
    "399102",
    "399673",
    "399295",
    "399296",
    "000688",
    "000680",
    "000685",
    "000698",
    "931643",
)
_OVERSEAS_INDEX_PUBLISHERS = (
    "标普",
    "S&P",
    "纳斯达克",
    "NASDAQ",
    "MSCI",
    "富时",
    "FTSE",
    "日经",
    "NIKKEI",
    "道琼斯",
    "DOW",
    "STOXX",
    "DAX",
    "东证",
    "TOPIX",
    "韩国",
    "KRX",
    "泛欧",
    "EURONEXT",
    "印度",
    "NIFTY",
    "沙特",
)
_HK_INDEX_PUBLISHERS = ("恒生", "HANG SENG", "HSI")
_BOND_INDEX_PUBLISHERS = ("中债", "中央国债", "上清所", "CHINABOND", "SHCH")


@dataclass(frozen=True, slots=True)
class ETFRuleClassification:
    """Derived trading and NAV rules for a single ETF."""

    etf_category: ETFCategory
    settlement_cycle: Literal[0, 1]
    price_limit_rate: float
    nav_lag_days: int


def is_lof_instrument(
    *,
    ticker: str,
    name: str,
    fund_type: str | None = None,
) -> bool:
    """Return True if an instrument record is an LOF or non-ETF fund."""
    upper_name = name.upper()
    upper_type = (fund_type or "").upper()
    if "LOF" in upper_name or upper_type == "LOF":
        return True
    if (
        upper_type
        and "ETF" not in upper_type
        and upper_type
        not in {"股票型", "债券型", "商品型", "货币型", "QDII", "境内", "跨境"}
    ):
        return True
    return "ETF" not in upper_name and ticker.startswith(("16", "50"))


def classify_etf_record(
    *,
    ticker: str,
    name: str,
    index_name: str | None = None,
    etf_type: str | None = None,
    index_code: str | None = None,
    index_publisher: str | None = None,
) -> ETFRuleClassification:
    """Derive category, T+0/T+1, price_limit_rate, and QDII NAV lag for one ETF."""
    combined = f"{name} {index_name or ''}".upper()
    etf_type_upper = (etf_type or "").strip().upper()
    pub_upper = (index_publisher or "").strip().upper()
    idx_code_upper = (index_code or "").strip().upper()

    if (
        "货币" in etf_type_upper
        or "MONEY" in etf_type_upper
        or any(kw.upper() in combined for kw in _MONEY_MARKET_KEYWORDS)
    ):
        return ETFRuleClassification(
            etf_category="money_market",
            settlement_cycle=0,
            price_limit_rate=0.10,
            nav_lag_days=0,
        )

    if (
        "债" in etf_type_upper
        or "BOND" in etf_type_upper
        or any(pub in pub_upper for pub in _BOND_INDEX_PUBLISHERS)
        or any(kw.upper() in combined for kw in _BOND_KEYWORDS)
    ):
        return ETFRuleClassification(
            etf_category="bond",
            settlement_cycle=0,
            price_limit_rate=0.10,
            nav_lag_days=0,
        )

    is_gold_equity = any(kw.upper() in combined for kw in _GOLD_EQUITY_EXCLUSIONS)
    if (
        "商品" in etf_type_upper
        or "COMMODITY" in etf_type_upper
        or (
            not is_gold_equity
            and any(kw.upper() in combined for kw in _GOLD_COMMODITY_KEYWORDS)
        )
    ):
        return ETFRuleClassification(
            etf_category="gold_commodity",
            settlement_cycle=0,
            price_limit_rate=0.10,
            nav_lag_days=0,
        )

    if any(pub in pub_upper for pub in _HK_INDEX_PUBLISHERS) or any(
        kw.upper() in combined for kw in _HK_KEYWORDS
    ):
        return ETFRuleClassification(
            etf_category="hk_connect",
            settlement_cycle=0,
            price_limit_rate=0.10,
            nav_lag_days=0,
        )

    is_explicit_domestic = "境内" in etf_type_upper and "跨境" not in etf_type_upper
    is_qdii_meta = "QDII" in etf_type_upper or "跨境" in etf_type_upper
    if not is_explicit_domestic:
        is_qdii_meta = is_qdii_meta or any(
            pub in pub_upper for pub in _OVERSEAS_INDEX_PUBLISHERS
        )
    if is_qdii_meta or (
        not is_explicit_domestic
        and any(kw.upper() in combined for kw in _QDII_KEYWORDS)
    ):
        return ETFRuleClassification(
            etf_category="cross_border_qdii",
            settlement_cycle=0,
            price_limit_rate=0.10,
            nav_lag_days=DEFAULT_QDII_NAV_LAG_DAYS,
        )

    price_limit_rate = (
        0.20
        if (
            any(kw.upper() in combined for kw in _TWENTY_PCT_KEYWORDS)
            or ticker.startswith("588")
            or any(
                idx_code_upper.startswith(prefix)
                for prefix in _TWENTY_PCT_INDEX_PREFIXES
            )
        )
        else 0.10
    )

    if any(kw.upper() in combined for kw in _DIVIDEND_KEYWORDS):
        category: ETFCategory = "dividend"
    elif any(kw.upper() in combined for kw in _BROAD_KEYWORDS):
        category = "broad_equity"
    else:
        category = "sector_theme"

    return ETFRuleClassification(
        etf_category=category,
        settlement_cycle=1,
        price_limit_rate=price_limit_rate,
        nav_lag_days=0,
    )


def is_t0_etf_category(raw_category: str | None) -> bool:
    """Return True when ``raw_category`` settles T+0 under SSE/SZSE ETF rules."""
    if not raw_category:
        return False
    return raw_category.strip().lower() in _T0_ETF_CATEGORY_ALIASES


def resolve_etf_board_segment(raw_category: str | None) -> str:
    """Normalize an ETF category or alias into canonical ``*_etf`` board segment."""
    cat = (raw_category or "equity").strip().lower()
    if not cat:
        cat = "equity"
    if cat in _ETF_BOARD_SEGMENT_ALIASES:
        return _ETF_BOARD_SEGMENT_ALIASES[cat]
    return cat if cat.endswith("_etf") else f"{cat}_etf"


def resolve_etf_trading_category(
    raw_category: str | None,
) -> ETFTradingCategory | None:
    """Map an ETF category or board segment to its 6-bucket trading rule category."""
    segment = resolve_etf_board_segment(raw_category)
    return _ETF_TRADING_CATEGORY_BY_SEGMENT.get(segment)


def etf_board_segment_label(board_segment: str) -> str:
    """Return human-readable Chinese display label for an ETF board segment."""
    return _ETF_BOARD_SEGMENT_LABELS.get(board_segment, board_segment)


_SSE_ETF_PREFIXES: Final[frozenset[int]] = frozenset(
    {
        *range(510, 519),
        520,
        526,
        530,
        551,
        *range(560, 564),
        581,
        588,
        589,
    }
)
_SZSE_ETF_PREFIXES: Final[frozenset[int]] = frozenset({158, 159})
_EXCHANGE_ALIASES: Final[dict[str, str]] = {
    "SH": "SSE",
    "SZ": "SZSE",
    "BJ": "BSE",
    "SSE": "SSE",
    "SZSE": "SZSE",
    "BSE": "BSE",
    "CSI": "CSI",
}
_SUFFIX_TO_EXCHANGE: Final[dict[str, str]] = {"SH": "SSE", "SZ": "SZSE"}
_ALLOWED_ETF_FUND_TYPES: Final[frozenset[str]] = frozenset(
    {"股票型", "债券型", "商品型", "货币型", "QDII", "境内", "跨境"}
)
_SIX_DIGIT_LEN: Final[int] = 6


@dataclass(frozen=True, slots=True)
class ETFMasterEligibility:
    """Authoritative ETF eligibility verdict for master, ranking, and panels."""

    eligible: bool
    exclusion_reasons: tuple[str, ...]
    first_exclusion_reason: str | None
    category: str | None
    asset_class_group: ETFAssetClassGroup | None


def _is_reit_code(base: str, suffix: str) -> bool:
    code_num = int(base)
    if suffix == "SH":
        return (508000 <= code_num <= 508099) or (508600 <= code_num <= 508799)
    if suffix == "SZ":
        return (180101 <= code_num <= 180999) or (181001 <= code_num <= 181999)
    return False


def _add_reason(reasons: list[str], reason: str) -> None:
    if reason not in reasons:
        reasons.append(reason)


def _check_exchange_and_prefix(
    *,
    reasons: list[str],
    base: str,
    suffix: str,
    has_valid_suffix: bool,
    norm_exch: str | None,
) -> None:
    if (norm_exch is not None and norm_exch not in {"SSE", "SZSE"}) or (
        has_valid_suffix
        and norm_exch is not None
        and norm_exch != _SUFFIX_TO_EXCHANGE[suffix]
    ):
        _add_reason(reasons, "exchange_code_mismatch")

    if not (has_valid_suffix and len(base) == _SIX_DIGIT_LEN and base.isdigit()):
        return
    prefix = int(base[:3])
    in_sse_prefix = prefix in _SSE_ETF_PREFIXES
    in_szse_prefix = prefix in _SZSE_ETF_PREFIXES
    effective_exch = norm_exch or _SUFFIX_TO_EXCHANGE[suffix]
    if (in_sse_prefix and (suffix == "SZ" or effective_exch == "SZSE")) or (
        in_szse_prefix and (suffix == "SH" or effective_exch == "SSE")
    ):
        _add_reason(reasons, "exchange_code_mismatch")
    elif not (
        (suffix == "SH" and in_sse_prefix) or (suffix == "SZ" and in_szse_prefix)
    ):
        _add_reason(reasons, "retired_or_unverified_code")


def _check_non_etf_product_rules(
    *,
    reasons: list[str],
    base: str,
    suffix: str,
    is_six_digit_exchange: bool,
    name: str,
    fund_type: str | None,
) -> None:
    upper_name = name.upper()
    upper_type = (fund_type or "").strip().upper()
    if is_six_digit_exchange and _is_reit_code(base, suffix):
        _add_reason(reasons, "non_etf_reit")
    is_lof_or_feeder = (
        "LOF" in upper_name
        or "联接" in name
        or upper_type == "LOF"
        or (
            bool(upper_type)
            and "ETF" not in upper_type
            and upper_type not in _ALLOWED_ETF_FUND_TYPES
        )
        or (
            is_six_digit_exchange
            and (
                (suffix == "SH" and base.startswith(("501", "502", "506")))
                or (suffix == "SZ" and base.startswith("16"))
            )
        )
    )
    if is_lof_or_feeder:
        _add_reason(reasons, "non_etf_lof_or_feeder")
    if is_six_digit_exchange and suffix == "SZ" and base.startswith(("150", "151")):
        _add_reason(reasons, "non_etf_structured")
    if is_six_digit_exchange and (
        (suffix == "SH" and base.startswith(("500", "5058")))
        or (suffix == "SZ" and base.startswith("184"))
    ):
        _add_reason(reasons, "non_etf_closed_end")
    if is_six_digit_exchange and suffix == "SH" and base.startswith("519"):
        _add_reason(reasons, "non_etf_open_fund")


def _check_code_and_product_rules(
    *,
    reasons: list[str],
    code: str,
    name: str,
    exchange: str | None,
    fund_type: str | None,
) -> None:
    base, dot, suffix = code.partition(".")
    has_valid_suffix = bool(dot) and suffix in _SUFFIX_TO_EXCHANGE
    norm_exch = _EXCHANGE_ALIASES.get(exchange.strip().upper()) if exchange else None

    if dot and suffix == "OF":
        _add_reason(reasons, "off_exchange_otc")
    elif not has_valid_suffix or len(base) != _SIX_DIGIT_LEN or not base.isdigit():
        _add_reason(reasons, "retired_or_unverified_code")

    is_six_digit_exchange = (
        has_valid_suffix and len(base) == _SIX_DIGIT_LEN and base.isdigit()
    )
    _check_non_etf_product_rules(
        reasons=reasons,
        base=base,
        suffix=suffix,
        is_six_digit_exchange=is_six_digit_exchange,
        name=name,
        fund_type=fund_type,
    )
    _check_exchange_and_prefix(
        reasons=reasons,
        base=base,
        suffix=suffix,
        has_valid_suffix=has_valid_suffix,
        norm_exch=norm_exch,
    )


def evaluate_orphan_etf_eligibility() -> ETFMasterEligibility:
    """Return authoritative rejection verdict for an orphan bar without master row."""
    return ETFMasterEligibility(
        eligible=False,
        exclusion_reasons=("orphan_bar_no_master",),
        first_exclusion_reason="orphan_bar_no_master",
        category=None,
        asset_class_group=None,
    )


def evaluate_etf_master_eligibility(
    *,
    ticker: str | None,
    name: str | None = None,
    asset_class: str | None = "etf",
    exchange: str | None = None,
    etf_category: str | None = None,
    fund_type: str | None = None,
    list_date: date | None = None,
    delist_date: date | None = None,
    target_date: date | None = None,
) -> ETFMasterEligibility:
    """Evaluate authoritative ETF eligibility with zero silent category fallback."""
    reasons: list[str] = []
    if asset_class is None or asset_class.strip().lower() != "etf":
        _add_reason(reasons, "non_etf_asset_class")

    code = (ticker or "").strip().upper()
    _check_code_and_product_rules(
        reasons=reasons,
        code=code,
        name=(name or "").strip(),
        exchange=exchange,
        fund_type=fund_type,
    )

    if list_date is None:
        _add_reason(reasons, "listing_date_unverified")
    elif target_date is not None and list_date > target_date:
        _add_reason(reasons, "not_yet_listed")
    if (
        target_date is not None
        and delist_date is not None
        and delist_date <= target_date
    ):
        _add_reason(reasons, "delisted")

    norm_cat = etf_category.strip().lower() if etf_category else ""
    group = _ETF_ASSET_GROUP_ALIASES.get(norm_cat) if norm_cat else None
    category: str | None = norm_cat if group is not None else None
    if group is None:
        _add_reason(reasons, "category_unverified")

    reason_tuple = tuple(reasons)
    return ETFMasterEligibility(
        eligible=not reason_tuple,
        exclusion_reasons=reason_tuple,
        first_exclusion_reason=reason_tuple[0] if reason_tuple else None,
        category=category,
        asset_class_group=group,
    )


def resolve_etf_asset_class_group(
    raw_category: str | None,
    *,
    ticker: str = "",
    name: str = "",
) -> ETFAssetClassGroup:
    """Resolve canonical 6-group market dashboard ETF asset-class bucket."""
    if raw_category:
        normalized = _ETF_ASSET_GROUP_ALIASES.get(raw_category.strip().lower())
        if normalized is not None:
            return normalized
    classified = classify_etf_record(ticker=ticker, name=name)
    return _ETF_ASSET_GROUP_ALIASES.get(classified.etf_category, "sector_theme")
