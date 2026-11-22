"""ETF 适配器实现."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl
from ditto_platform.foundation import Metrics, logger, traced

from ditto_data.catalog.dataset_spec import ETF_DAILY_MARKET_RAW_ROWS
from ditto_data.catalog.source_observation import source_observation_ids
from ditto_data.config import DataSourceSettings
from ditto_data.errors.network import SourceFetchError
from ditto_data.sources.tushare.adapters._guards import assert_single_trade_date
from ditto_data.sources.tushare.adapters.base import BaseTushareAdapter
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.processors.error_handler import (
    tushare_fetch_error_handler,
)
from ditto_data.sources.tushare.processors.mappings import (
    ETF_BASIC_MAPPING,
    ETF_NAV_MAPPING,
    FUND_ADJ_MAPPING,
    FUND_SHARE_MAPPING,
)
from ditto_data.sources.tushare.processors.mappings.capital import ETF_DIVIDEND_MAPPING
from ditto_data.sources.tushare.processors.transformer import TushareDataTransformer

# 日更滚动回看窗：QDII 净值公布 T+1/T+2，7 天覆盖节假日顺延（#483）
_NAV_LOOKBACK_DAYS = 7


def _yyyymmdd_range(ts_start: str, ts_end: str) -> list[str]:
    """闭区间逐日序列（YYYYMMDD）."""
    start = date(int(ts_start[:4]), int(ts_start[4:6]), int(ts_start[6:8]))
    end = date(int(ts_end[:4]), int(ts_end[4:6]), int(ts_end[6:8]))
    days: list[str] = []
    current = start
    while current <= end:
        days.append(current.strftime("%Y%m%d"))
        current += timedelta(days=1)
    return days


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


def _non_etf_quotes(ticker: pl.Expr, trade_date: str) -> pl.Expr:
    # SSE 2026 code allocation guide and SZSE LOF business guide.
    lof_or_closed_end = ticker.str.contains(
        r"^(50[012][0-9]{3}|5058[0-9]{2}|5060[0-9]{2})\.SH$|^16[0-9]{4}\.SZ$"
    )
    otc = ticker.str.contains(r"^[A-Z0-9]+\.OF$")
    return lof_or_closed_end | otc | _reit_codes(ticker, trade_date.replace("-", ""))


def _exchange_listings(reference: pl.DataFrame) -> pl.DataFrame:
    if reference.is_empty():
        return reference
    return reference.filter(
        pl.col("list_date").is_not_null() & pl.col("exchange").is_in(["SSE", "SZSE"])
    )


def _listing_tickers(listings: pl.DataFrame) -> frozenset[str]:
    if listings.is_empty():
        raise SourceFetchError(
            message=(
                "etf_basic returned no rows; cannot establish the ETF "
                "universe for fund_daily intersection (#513)"
            ),
            source="tushare",
        )
    return frozenset(listings["source_ticker"].to_list())


def _venue_aliases(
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


class ETFTushareAdapter(BaseTushareAdapter):
    """
    ETF Tushare 适配器.

    专门处理 ETF 相关数据获取，包括：
    - ETF 基本信息
    - ETF 日线数据
    - 基金复权因子
    - 基金净值

    品种边界（#513）：fund_daily/fund_adj/fund_nav 的全市场响应会混入
    LOF 等非 ETF 品种（#1891），本 adapter 统一按 etf_basic universe
    交集过滤（按日模式）并拒绝非 universe 标的（按标的模式）。
    """

    def __init__(
        self,
        token: str | None = None,
        settings: DataSourceSettings | None = None,
        *,
        _client: TushareClient | None = None,
    ) -> None:
        super().__init__(token, settings, _client=_client)
        # fund_daily 全市场拉取会混入 LOF 等非 ETF 品种（#1891），
        # 按 etf_basic 口径做 universe 交集（#513）。进程内缓存一份。
        self._etf_universe: frozenset[str] | None = None

    def _load_etf_universe(self) -> frozenset[str]:
        """
        Load (and cache) the ETF ticker universe from etf_basic.

        空清单视为源侧异常并显式失败：静默空 universe 会把 etf_daily
        的全市场拉取整体过滤为空（fail-closed）。
        """
        if self._etf_universe is None:
            self._etf_universe = _listing_tickers(self.fetch_etf_basic())
        return self._etf_universe

    def _require_etf_ticker(self, source_ticker: str, dataset: str) -> None:
        """按标的模式拒绝非 ETF 品种（如 LOF），防止污染 ETF 域表（#513）."""
        if source_ticker not in self._load_etf_universe():
            raise ValueError(
                f"source_ticker {source_ticker} is not in the etf_basic "
                + f"universe; {dataset} only accepts ETF instruments (#513)"
            )

    def fetch_etf_basic(self) -> pl.DataFrame:
        """
        获取 ETF 基本信息.

        Returns:
            DataFrame with columns:
            - source_ticker: Source code (e.g., "510300.SH")
            - ticker: Display ticker (e.g., "510300")
            - name: ETF name
            - exchange: Exchange code
            - list_date: Listing date

        Raises:
            SourceFetchError: If fetch fails.

        """
        return _exchange_listings(self._fetch_etf_basic())

    @traced("source.tushare.fetch_etf_basic")
    def _fetch_etf_basic(self) -> pl.DataFrame:
        logger.info(
            "Fetching Tushare ETF basic info",
            event="tushare_etf_basic_fetch_start",
        )

        with tushare_fetch_error_handler("etf_basic", "etf_basic"):
            response = self._client.query(
                api_name="etf_basic",
                fields="ts_code,csname,list_date,list_status,index_code,etf_type",
            )

            return TushareDataTransformer.transform(
                response, "etf_basic", ETF_BASIC_MAPPING
            )

    @traced("source.tushare.fetch_etf_daily")
    def fetch_etf_daily(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """
        获取 ETF 日线 OHLCV 数据.

        支持两种查询模式：
        - 按日期批量：指定 trade_date
        - 按标的+时间段：指定 source_ticker + start_date + end_date

        Args:
            trade_date: Trade date (YYYY-MM-DD). 与 source_ticker 互斥.
            source_ticker: Source code (e.g., "510300.SH").
            start_date: Start date (YYYY-MM-DD). 与 source_ticker 配合使用.
            end_date: End date (YYYY-MM-DD). 与 source_ticker 配合使用.

        Returns:
            DataFrame with columns (matching ETF_DAILY_SCHEMA):
            - source_ticker: Source code
            - trade_date: Date
            - open, high, low, close, pre_close: Float64
            - volume, amount: Float64
            - pct_change: Float64

        Raises:
            ValueError: 参数组合无效.
            SourceFetchError: If fetch fails.
            SourceTransformationError: If data transformation fails.

        """
        # 参数校验
        if trade_date and source_ticker:
            raise ValueError("trade_date 和 source_ticker 互斥, 不能同时指定")

        if not trade_date and not source_ticker:
            raise ValueError("必须指定 trade_date 或 source_ticker 之一")

        # 按日期批量查询
        if trade_date:
            return self._fetch_etf_daily_by_date(trade_date)

        # 按标的+时间段查询（此时 source_ticker 必定不为 None）
        if not source_ticker or not start_date or not end_date:
            raise ValueError("按标的查询必须指定 source_ticker、start_date 和 end_date")

        return self._fetch_etf_daily_by_ticker(source_ticker, start_date, end_date)

    def _fetch_etf_daily_by_date(self, trade_date: str) -> pl.DataFrame:
        """按日期获取 ETF 日线数据（与 etf_basic universe 交集过滤）."""
        logger.info(
            "Fetching Tushare ETF daily",
            event="tushare_etf_daily_fetch_start",
            trade_date=trade_date,
        )

        prior_observations = len(source_observation_ids())

        with tushare_fetch_error_handler("etf_daily", "fund_daily"):
            ts_date = trade_date.replace("-", "")
            response = self._client.query(
                api_name="fund_daily",
                ts_code="",
                trade_date=ts_date,
                fields="ts_code,trade_date,open,high,low,close,pre_close,vol,amount,pct_chg",
            )
            assert_single_trade_date(
                response,
                expected=ts_date,
                dataset="etf_daily",
            )

        has_raw_quotes = len(source_observation_ids()) > prior_observations
        classified = self._filter_non_etf_rows(response, trade_date=trade_date)
        bars = TushareDataTransformer.transform_daily_ohlcv(classified, "etf_daily")
        # Only ingestion with newly retained raw quote pages can issue a scope witness.
        if not has_raw_quotes:
            return bars
        return bars.with_columns(
            pl.lit(response.height, dtype=pl.UInt32).alias(ETF_DAILY_MARKET_RAW_ROWS)
        )

    def _filter_non_etf_rows(
        self, response: pl.DataFrame, *, trade_date: str | None = None
    ) -> pl.DataFrame:
        """
        Intersect fund_daily rows with the etf_basic universe (#513).

        交易日行情要求能解释原始响应的每一行，其他接口沿用名单交集。
        """
        if response.is_empty():
            if trade_date is not None:
                self._load_etf_universe()
            return response
        ticker = pl.col("ts_code")
        venue_aliases: dict[str, str | None] = {}
        if (
            trade_date is not None
            and response.select(ticker.str.ends_with(".OF").any()).item()
        ):
            # These rows may contradict the cached exchange roster. Preserve the
            # actual reference response in the same unit as the market quotes.
            reference = self._fetch_etf_basic()
            listings = _exchange_listings(reference).filter(
                pl.col("list_date") <= date.fromisoformat(trade_date)
            )
            universe = _listing_tickers(listings)
            venue_aliases = _venue_aliases(reference, listings, universe)
        else:
            universe = self._load_etf_universe()
        is_etf = ticker.is_in(universe).fill_null(False)
        kept = response.filter(is_etf)
        if trade_date is None:
            if dropped := response.height - kept.height:
                logger.warning(
                    "Fund response returned rows outside the ETF roster",
                    event="tushare_etf_daily_non_etf_dropped",
                    dropped_rows=dropped,
                )
            return kept

        has_etf_claim = ticker.is_in(list(venue_aliases)).fill_null(False)
        excluded = (
            ~is_etf
            & ~has_etf_claim
            & _non_etf_quotes(ticker, trade_date).fill_null(False)
        )
        unresolved = response.filter(~(is_etf | excluded | has_etf_claim)).select(
            "ts_code"
        )
        alias_quotes = response.filter(has_etf_claim)
        duplicate_aliases = 0
        if not alias_quotes.is_empty():
            # A venue mismatch cannot exclude a claimed ETF. Require its exchange
            # quote in the same response, with every quoted field identical.
            quote_columns = [
                "exchange_ticker",
                *(name for name in response.columns if name != "ts_code"),
            ]
            unmatched = (
                alias_quotes.with_columns(
                    ticker.replace_strict(venue_aliases, return_dtype=pl.String).alias(
                        "exchange_ticker"
                    )
                )
                .join(
                    kept.rename({"ts_code": "exchange_ticker"}),
                    on=quote_columns,
                    how="anti",
                )
                .select("ts_code")
            )
            duplicate_aliases = alias_quotes.height - unmatched.height
            unresolved = pl.concat([unresolved, unmatched])
        observations = source_observation_ids()
        logger.info(
            "ETF daily market response scope",
            event="tushare_etf_daily_market_scope",
            trade_date=trade_date,
            raw_rows=response.height,
            etf_rows=kept.height,
            out_of_scope_rows=(
                response.height - kept.height - unresolved.height - duplicate_aliases
            ),
            duplicate_alias_rows=duplicate_aliases,
            unresolved_rows=unresolved.height,
            source_observations=observations,
        )
        if not unresolved.is_empty():
            # Discard the cached roster so the next repair can observe additions.
            self._etf_universe = None
            codes = unresolved["ts_code"].unique().sort().head(20).to_list()
            raise SourceFetchError(
                message=(
                    f"{trade_date} ETF coverage pending: {response.height} raw rows, "
                    f"{kept.height} ETF rows, {unresolved.height} unresolved rows "
                    f"({codes}). Source observations: "
                    f"{', '.join(observations) or 'none'}"
                ),
                source="tushare",
            )
        return kept

    def fetch_etf_dividend(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """Read fund_div cash facts under the ETF's actual exchange ticker."""
        # ann_date alone cannot prove coverage of later implementation dates.
        # Fetch the instrument's complete history, then apply knowledge bounds.
        if trade_date or not source_ticker or not start_date or not end_date:
            raise ValueError("ETF dividends require ticker and announcement bounds")
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
        if start > end:
            raise ValueError(
                "ETF dividend history requires ordered announcement bounds"
            )
        self._require_etf_ticker(source_ticker, "etf_dividend")
        with tushare_fetch_error_handler("etf_dividend", "fund_div"):
            # net_ex_date/base_unit 是 fund_div 事件身份列（票 local-022，
            # doc_id=120 全 16 列默认显示）：#1942 时期同事件两行仅这两列
            # 不同，五列投影下塌缩为完全重复、写侧 KEEP_FIRST 静默取先见
            # 者；2026-11 实测源端已坍缩为单行（7 只分红 ETF 验证），补列
            # 防形态回归。
            response = self._client.query(
                api_name="fund_div",
                fields="ts_code,ann_date,imp_anndate,div_proc,record_date,ex_date,"
                + "pay_date,div_cash,net_ex_date,base_unit",
                ts_code=source_ticker,
            )
            if (
                not response.is_empty()
                and response.filter(pl.col("ts_code") != source_ticker).height
            ):
                raise ValueError("fund_div returned a different trading identity")
            frame = TushareDataTransformer.transform(
                response, "etf_dividend", ETF_DIVIDEND_MAPPING
            )
            # #1942 保险：行对若回归（同事件仅 net_ex_date/base_unit 不同），
            # 确定性保留有值行，不把选择权交给写侧 KEEP_FIRST 的到达序。
            # 排序键=两列值降序 nulls_last（对抗轴 F3：仅排 null 标志时
            # 双有值修订对按到达序平局胜出，同数据不同序产生不同载荷）。
            identity = [
                column
                for column in frame.columns
                if column not in {"net_ex_date", "base_unit"}
            ]
            frame = (
                frame.sort(
                    by=["net_ex_date", "base_unit"],
                    descending=[True, True],
                    nulls_last=True,
                )
                .unique(subset=identity, keep="first")
                .sort(identity)
            )
            # Only implemented rows must be datable: 预案/决案 announcements
            # legitimately lack imp_anndate and are filtered downstream by
            # div_proc; an undatable 实施 row would silently shrink coverage.
            if frame.filter(pl.col("div_proc") == "实施")[
                "knowledge_date"
            ].null_count():
                raise ValueError(
                    "ETF dividend announcement/implementation date unknown"
                )
            frame = frame.filter(pl.col("knowledge_date").is_between(start, end))
            return frame.with_columns(
                pl.col("knowledge_date").alias("effective_from"),
                pl.lit(None, dtype=pl.Date).alias("effective_to"),
            )

    def _fetch_etf_daily_by_ticker(
        self,
        source_ticker: str,
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        """按标的+时间段获取 ETF 日线数据（内部方法）."""
        logger.info(
            "Fetching Tushare ETF daily by ticker",
            event="tushare_etf_daily_ticker_fetch_start",
            source_ticker=source_ticker,
            start_date=start_date,
            end_date=end_date,
        )

        self._require_etf_ticker(source_ticker, "etf_daily")

        with tushare_fetch_error_handler("etf_daily", "fund_daily"):
            ts_start = start_date.replace("-", "")
            ts_end = end_date.replace("-", "")
            response = self._client.query(
                api_name="fund_daily",
                ts_code=source_ticker,
                start_date=ts_start,
                end_date=ts_end,
                fields="ts_code,trade_date,open,high,low,close,pre_close,vol,amount,pct_chg",
            )

            return TushareDataTransformer.transform_daily_ohlcv(
                response,
                "etf_daily",
            )

    @traced("source.tushare.fetch_fund_adj")
    def fetch_fund_adj(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """
        获取 ETF/基金复权因子.

        支持两种查询模式：
        - 按日期批量：指定 trade_date
        - 按标的+时间段：指定 source_ticker + start_date + end_date

        Args:
            trade_date: Trade date (YYYY-MM-DD). 与 source_ticker 互斥.
            source_ticker: Source code (e.g., "510300.SH").
            start_date: Start date (YYYY-MM-DD). 与 source_ticker 配合使用.
            end_date: End date (YYYY-MM-DD). 与 source_ticker 配合使用.

        Returns:
            DataFrame with columns:
            - source_ticker: Source code
            - trade_date: Date
            - knowledge_date: Date (PIT safety: when this data became known)
            - adj_factor: Float64

        Raises:
            ValueError: 参数组合无效.
            SourceFetchError: If fetch fails.

        """
        # 参数校验
        if trade_date and source_ticker:
            raise ValueError("trade_date 和 source_ticker 互斥, 不能同时指定")

        if not trade_date and not source_ticker:
            raise ValueError("必须指定 trade_date 或 source_ticker 之一")

        # 按日期批量查询
        if trade_date:
            return self._fetch_fund_adj_by_date(trade_date)

        # 按标的+时间段查询（此时 source_ticker 必定不为 None）
        if not source_ticker or not start_date or not end_date:
            raise ValueError("按标的查询必须指定 source_ticker、start_date 和 end_date")

        return self._fetch_fund_adj_by_ticker(source_ticker, start_date, end_date)

    def _fetch_fund_adj_by_date(self, trade_date: str) -> pl.DataFrame:
        """按日期获取 ETF/基金复权因子（与 etf_basic universe 交集过滤）."""
        logger.info(
            "Fetching Tushare fund adj factors",
            event="tushare_fund_adj_fetch_start",
            trade_date=trade_date,
        )

        self._load_etf_universe()

        with tushare_fetch_error_handler("fund_adj", "fund_adj"):
            ts_date = trade_date.replace("-", "")
            response = self._client.query(
                api_name="fund_adj",
                fields="ts_code,trade_date,adj_factor",
                trade_date=ts_date,
            )
            assert_single_trade_date(
                response,
                expected=ts_date,
                dataset="fund_adj",
            )

            response = self._filter_non_etf_rows(response)
            return TushareDataTransformer.transform(
                response, "fund_adj", FUND_ADJ_MAPPING
            )

    def _fetch_fund_adj_by_ticker(
        self,
        source_ticker: str,
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        """按标的+时间段获取 ETF/基金复权因子（内部方法）."""
        logger.info(
            "Fetching Tushare fund adj by ticker",
            event="tushare_fund_adj_ticker_fetch_start",
            source_ticker=source_ticker,
            start_date=start_date,
            end_date=end_date,
        )

        self._require_etf_ticker(source_ticker, "fund_adj")

        with tushare_fetch_error_handler("fund_adj", f"fund_adj:{source_ticker}"):
            ts_start = start_date.replace("-", "")
            ts_end = end_date.replace("-", "")
            response = self._client.query(
                api_name="fund_adj",
                ts_code=source_ticker,
                start_date=ts_start,
                end_date=ts_end,
                fields="ts_code,trade_date,adj_factor",
            )

            return TushareDataTransformer.transform(
                response, "fund_adj", FUND_ADJ_MAPPING
            )

    @traced("source.tushare.fetch_fund_nav")
    def fetch_fund_nav(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """
        获取 ETF/基金单位净值（#483）.

        支持两种查询模式：
        - 按日期：指定 trade_date——逐日查询 nav_date ∈ [D-7, D]（该端点
          全市场仅支持 nav_date 单日参数（2026-10-05 实测），滚动逐日 +
          幂等上写接住 QDII 晚 1-2 个自然日公布的净值；ann_date 参数
          不被接受）；
        - 按标的+时间段：source_ticker + start_date/end_date（nav_date
          区间，接受范围参数）.

        Returns:
            [source_ticker, trade_date(=nav_date 估值日), knowledge_date(=ann_date
            披露日，未知保持 null), unit_nav, acc_nav].

        """
        if trade_date and source_ticker:
            raise ValueError("trade_date 和 source_ticker 互斥, 不能同时指定")
        if not trade_date and not source_ticker:
            raise ValueError("必须指定 trade_date 或 source_ticker 之一")

        if trade_date:
            target = trade_date.replace("-", "")
            lookback = (
                date.fromisoformat(trade_date) - timedelta(days=_NAV_LOOKBACK_DAYS)
            ).strftime("%Y%m%d")
            return self._fetch_fund_nav_window(None, lookback, target, trade_date)
        if not start_date or not end_date:
            raise ValueError("按标的查询必须指定 start_date 和 end_date")
        return self._fetch_fund_nav_window(
            source_ticker,
            start_date.replace("-", ""),
            end_date.replace("-", ""),
            trade_date=f"{start_date}~{end_date}",
        )

    def _fetch_fund_nav_window(
        self,
        source_ticker: str | None,
        ts_start: str,
        ts_end: str,
        trade_date: str,
    ) -> pl.DataFrame:
        """fund_nav 按 nav_date 区间取数（source_ticker 为空 = 全市场）."""
        scope = f":{source_ticker}" if source_ticker else ""
        logger.info(
            "Fetching Tushare fund NAV",
            event="tushare_fund_nav_fetch_start",
            trade_date=trade_date,
            source_ticker=source_ticker,
        )
        fields = "ts_code,ann_date,nav_date,unit_nav,accum_nav"
        if source_ticker:
            self._require_etf_ticker(source_ticker, "etf_nav")
        else:
            self._load_etf_universe()
        with tushare_fetch_error_handler("etf_nav", f"fund_nav{scope}"):
            if source_ticker:
                response = self._client.query(
                    api_name="fund_nav",
                    fields=fields,
                    ts_code=source_ticker,
                    start_date=ts_start,
                    end_date=ts_end,
                )
            else:
                # 全市场：端点只接受 nav_date 单日，滚动窗逐日查询后拼接；
                # 逐日守卫响应行落在请求 nav_date（#585 日期一致性）。
                frames: list[pl.DataFrame] = []
                for day in _yyyymmdd_range(ts_start, ts_end):
                    day_frame = self._client.query(
                        api_name="fund_nav", fields=fields, nav_date=day
                    )
                    assert_single_trade_date(
                        day_frame,
                        expected=day,
                        dataset="etf_nav:fund_nav",
                        column="nav_date",
                    )
                    frames.append(day_frame)
                response = (
                    pl.concat(frames, how="vertical_relaxed")
                    if frames
                    else pl.DataFrame()
                )
                response = self._filter_non_etf_rows(response)
            # Separate announcements for the same NAV date are distinct observations.
            # Keep conflicting same-announcement values for ingest validation.
            result = TushareDataTransformer.transform(
                response, f"etf_nav{scope}", ETF_NAV_MAPPING
            ).unique(maintain_order=True)
            if missing := result["knowledge_date"].null_count():
                logger.warning(
                    "ETF NAV disclosure unknown; display and reconciliation only",
                    event="tushare_fund_nav_unknown_disclosure",
                    row_count=result.height,
                    missing_disclosure_count=missing,
                )
            return result

    @traced("source.tushare.fetch_fund_share")
    def fetch_fund_share(
        self,
        trade_date: str | None = None,
        source_ticker: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """
        获取基金份额 (#522, fd_share 万份).

        支持两种查询模式：
        - 按日期：trade_date 全市场单日（ETF 逐日申报，OF 基金节奏不定，
          申报节奏口径勿套用日历期望）；
        - 按标的+时间段：source_ticker + start_date/end_date.

        Returns:
            [source_ticker, trade_date, knowledge_date(T+1), fd_share,
            fund_type, exchange].

        """
        logger.info(
            "Fetching Tushare fund share",
            event="tushare_fund_share_fetch_start",
            trade_date=trade_date,
            source_ticker=source_ticker,
        )
        market_day = (
            trade_date if not (source_ticker or start_date or end_date) else None
        )
        with tushare_fetch_error_handler("fund_share", "fund_share"):
            params: dict[str, str] = {
                "api_name": "fund_share",
                "fields": "ts_code,trade_date,fd_share,fund_type,market",
            }
            if trade_date:
                params["trade_date"] = trade_date.replace("-", "")
            if source_ticker:
                params["ts_code"] = source_ticker
            if start_date:
                params["start_date"] = start_date.replace("-", "")
            if end_date:
                params["end_date"] = end_date.replace("-", "")
            response = self._client.query(**params)
            if trade_date and not (start_date or end_date):
                # 单日形态守卫响应日（#585）。
                assert_single_trade_date(
                    response,
                    expected=trade_date.replace("-", ""),
                    dataset="fund_share",
                )
            result = TushareDataTransformer.transform(
                response, "fund_share", FUND_SHARE_MAPPING
            )
        if market_day is not None and not result.is_empty():
            ticker = pl.col("source_ticker")
            market = pl.col("exchange")
            reit = _reit_codes(ticker, market_day.replace("-", "")) & (
                ((market == "SH") & ticker.str.ends_with(".SH"))
                | ((market == "SZ") & ticker.str.ends_with(".SZ"))
            )
            otc = (market == "O") & ticker.str.contains(r"^[A-Z0-9]+\.OF$")
            out_of_scope = (reit | otc) & (pl.col("fund_type") != "ETF").fill_null(True)
            source_rows = result.height
            result = result.filter(~out_of_scope.fill_null(False))
            excluded = source_rows - result.height
            if excluded:
                observations = source_observation_ids()
                logger.info(
                    "Fund share response scope",
                    event="fund_share_response_scope",
                    trade_date=market_day,
                    out_of_scope_rows=excluded,
                    candidate_rows=result.height,
                    source_observations=observations,
                )
                if result.is_empty():
                    raise SourceFetchError(
                        message=(
                            "ETF coverage pending: received only "
                            f"{excluded} out-of-scope REIT or OTC rows. "
                            f"Source observations: {', '.join(observations) or 'none'}"
                        ),
                        source="tushare",
                    )
        Metrics.data_records.add(
            len(result),
            {"source": "tushare", "dataset": "fund_share", "status": "success"},
        )
        return result
