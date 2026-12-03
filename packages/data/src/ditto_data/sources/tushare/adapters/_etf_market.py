"""Exchange listing identity for Tushare ETF market responses."""

from collections.abc import Mapping
from dataclasses import dataclass

import polars as pl

from ditto_data.errors.network import SourceFetchError

# Issuer listing and exit dates for retired LOFs and closed-end funds.
_NON_ETF_WINDOWS = (
    ("1601231.SZ", "2011-07-25", "2016-08-17"),
    ("1618111.SZ", "2009-10-30", "2014-01-07"),
    ("1642051.SZ", "2010-09-17", "2015-05-07"),
    ("1648141.SZ", "2013-12-23", "2016-09-26"),
    ("184690.SZ", "1999-04-21", "2014-04-04"),
    ("184691.SZ", "1999-05-18", "2014-04-10"),
    ("184692.SZ", "1999-06-24", "2014-06-03"),
    ("184693.SZ", "1999-07-30", "2014-06-10"),
    ("184698.SZ", "1999-09-20", "2014-07-03"),
    ("184699.SZ", "1999-11-26", "2014-11-05"),
    ("184701.SZ", "2000-01-10", "2014-12-26"),
    ("184721.SZ", "2002-04-04", "2017-03-20"),
    ("184722.SZ", "2002-08-27", "2017-07-05"),
    ("184728.SZ", "2001-12-18", "2017-01-04"),
    ("184801.SZ", "2015-09-30", "2025-07-08"),
)


def _reit_codes(ticker: pl.Expr, compact_day: str) -> pl.Expr:
    """Check known trading ranges from the Shanghai and Shenzhen exchanges."""
    return (
        (
            (compact_day >= "20210621")
            & ticker.is_between(pl.lit("508000.SH"), pl.lit("508099.SH"))
        )
        | (
            (compact_day >= "20260618")
            & ticker.is_between(pl.lit("508600.SH"), pl.lit("508799.SH"))
        )
        | (
            (compact_day >= "20210621")
            & ticker.is_between(pl.lit("180101.SZ"), pl.lit("180999.SZ"))
        )
        | (
            (compact_day >= "20260903")
            & ticker.is_between(pl.lit("181001.SZ"), pl.lit("181999.SZ"))
        )
    ) & ticker.str.contains(r"^[0-9]{6}\.(SH|SZ)$")


def known_non_etf(ticker: pl.Expr, trade_date: str) -> pl.Expr:
    """Recognize dated non-ETF codes without inferring the identity of unknown rows."""
    # SSE 2026 code allocation guide and SZSE LOF business guide.
    lof_or_closed_end = ticker.str.contains(
        r"^(50[012][0-9]{3}|5058[0-9]{2}|5060[0-9]{2})\.SH$|^16[0-9]{4}\.SZ$"
    )
    # Explicit Tushare variants observed in fund_adj. The underlying products
    # are the 161022 ChiNext LOF and the 501049 Dongfanghong mixed fund.
    legacy_non_etf_variants = (
        (trade_date >= "2013-09-12") & (ticker == "161022!1.SZ")
    ) | ((trade_date >= "2017-11-15") & (ticker == "501049!1.SH"))
    # Tushare also used these two labels for the listed 161022 LOF share class.
    chinext_lof_quote_variants = ("2021-01-19" <= trade_date < "2024-01-31") & (
        ticker.is_in(["161022A.SZ", "1610221.SZ"])
    )
    # 161230 was the listed A share of a bond fund until 2018-09-18.
    fengli_bond_fund_variant = ("2016-02-25" <= trade_date < "2018-09-18") & (
        ticker == "1612301.SZ"
    )
    # The decorated Shanghai labels matched the listed non-ETF quotes on these days.
    shanghai_fund_variants = (
        trade_date in ("2018-12-20", "2018-12-24", "2018-12-26")
    ) & ticker.is_in(["5010021.SH", "5020001.SH", "5020201.SH", "5020561.SH"])
    otc = ticker.str.contains(r"^[A-Z0-9]+\.OF$")
    # SZSE Ver4.71 designated 150000–151999 for split-fund subshares.
    split_fund = (trade_date <= "2020-12-31") & ticker.str.contains(
        r"^15[01][0-9]{3}\.SZ$"
    )
    dated_non_etf = ticker.is_in(
        [code for code, first, end in _NON_ETF_WINDOWS if first <= trade_date < end]
    )
    return (
        lof_or_closed_end
        | legacy_non_etf_variants
        | chinext_lof_quote_variants
        | fengli_bond_fund_variant
        | shanghai_fund_variants
        | otc
        | split_fund
        | dated_non_etf
        | _reit_codes(ticker, trade_date.replace("-", ""))
    )


def exchange_listings(reference: pl.DataFrame) -> pl.DataFrame:
    if reference.is_empty():
        return reference
    return reference.filter(
        pl.col("list_date").is_not_null() & pl.col("exchange").is_in(["SSE", "SZSE"])
    )


def listing_tickers(listings: pl.DataFrame) -> frozenset[str]:
    if listings.is_empty():
        raise SourceFetchError(
            message=(
                "etf_basic returned no rows; cannot establish the ETF "
                "universe for fund_daily intersection (#513)"
            ),
            source="tushare",
        )
    return frozenset(listings["source_ticker"].to_list())


def venue_aliases(
    reference: pl.DataFrame, listings: pl.DataFrame, universe: frozenset[str]
) -> dict[str, str | None]:
    identity = ["ticker", "name", "list_date", "tracking_index"]
    exchange_identities = (
        listings.select(*identity, "source_ticker")
        .unique()
        .filter(pl.len().over("source_ticker") == 1)
    )
    aliases = (
        reference.filter(
            pl.col("source_ticker").is_not_null()
            & ~pl.col("source_ticker").is_in(universe)
        )
        .join(
            exchange_identities,
            on=identity,
            how="left",
            suffix="_exchange",
        )
        .group_by("source_ticker")
        .agg(
            pl.struct(identity).n_unique().alias("identity_count"),
            pl.col("source_ticker_exchange").unique(),
        )
        .select(
            "source_ticker",
            pl.when(
                pl.col("source_ticker").str.ends_with(".OF")
                & (pl.col("identity_count") == 1)
                & (pl.col("source_ticker_exchange").list.len() == 1)
            )
            .then(pl.col("source_ticker_exchange").list.first())
            .alias("exchange_ticker"),
        )
    )
    return dict(aliases.iter_rows())


@dataclass(frozen=True, slots=True)
class MarketQuoteClassification:
    """Disjoint outcomes for one unfiltered provider market response."""

    quotes: pl.DataFrame
    unresolved: pl.DataFrame
    duplicate_alias_rows: int
    out_of_scope_rows: int


def classify_market_quotes(
    response: pl.DataFrame,
    *,
    trade_date: str,
    universe: frozenset[str],
    aliases: Mapping[str, str | None],
) -> MarketQuoteClassification:
    """Keep listed ETF quotes and account for all other candidates."""
    ticker = pl.col("ts_code")
    is_etf = ticker.is_in(universe).fill_null(False)
    has_etf_claim = ticker.is_in(list(aliases)).fill_null(False)
    excluded = (
        ~is_etf & ~has_etf_claim & known_non_etf(ticker, trade_date).fill_null(False)
    )
    quotes = response.filter(is_etf)
    unresolved = response.filter(~(is_etf | excluded | has_etf_claim)).select("ts_code")
    alias_quotes = response.filter(has_etf_claim)
    duplicates = 0
    if not alias_quotes.is_empty():
        quote_columns = [
            "exchange_ticker",
            *(name for name in response.columns if name != "ts_code"),
        ]
        unmatched = (
            alias_quotes.with_columns(
                ticker.replace_strict(aliases, return_dtype=pl.String).alias(
                    "exchange_ticker"
                )
            )
            .join(
                quotes.rename({"ts_code": "exchange_ticker"}),
                on=quote_columns,
                how="anti",
            )
            .select("ts_code")
        )
        duplicates = alias_quotes.height - unmatched.height
        unresolved = pl.concat([unresolved, unmatched])
    return MarketQuoteClassification(
        quotes,
        unresolved,
        duplicates,
        response.height - quotes.height - unresolved.height - duplicates,
    )
