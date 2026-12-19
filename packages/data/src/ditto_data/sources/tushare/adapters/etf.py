"""ETF 适配器实现."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import polars as pl
from ditto_platform.foundation import Metrics, logger, traced
from tenacity import RetryError

from ditto_data.config import DataSourceSettings
from ditto_data.errors.network import DataSourceError, SourceFetchError
from ditto_data.sources.tushare.adapters._etf_market import (
    classify_market_quotes,
    exchange_listings,
    known_non_etf,
    listing_tickers,
    venue_aliases,
)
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


def _listed_fund_shares(result: pl.DataFrame, market_day: str | None) -> pl.DataFrame:
    if result.is_empty():
        return result
    ticker = pl.col("source_ticker")
    market = pl.col("exchange")
    venue_matches = market == ticker.str.extract(r"\.([A-Z]+)$", 1)
    if not result.select(venue_matches.fill_null(False).all()).item():
        raise SourceFetchError(
            message="etf_share_size returned inconsistent ticker or exchange",
            source="tushare",
        )
    out_of_scope = market == "BJ"
    if market_day is not None:
        out_of_scope |= known_non_etf(ticker, market_day)
    shares = result.filter(~out_of_scope.fill_null(False))
    if excluded := result.height - shares.height:
        logger.info(
            "Fund share response scope",
            event="fund_share_response_scope",
            trade_date=market_day,
            out_of_scope_rows=excluded,
            candidate_rows=shares.height,
        )
        if shares.is_empty():
            raise SourceFetchError(
                message=(
                    "ETF coverage pending: "
                    f"received only {excluded} out-of-scope fund rows."
                ),
                source="tushare",
                details={"failure_code": "ETF_COVERAGE_PENDING"},
            )
    return shares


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
            self._etf_universe = listing_tickers(self._fetch_exchange_listings())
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
        listings = self._fetch_exchange_listings()
        if listings.is_empty():
            return listings
        if not (listings["list_status"] == "D").any():
            return listings.with_columns(
                pl.lit(None, dtype=pl.Date).alias("delist_date")
            )
        return self._with_delisting_dates(listings)

    def _fetch_exchange_listings(self) -> pl.DataFrame:
        reference = self._fetch_etf_basic()
        listings = exchange_listings(reference)
        if discarded := reference.height - listings.height:
            logger.warning(
                "ETF reference rows excluded from the exchange listing roster",
                event="tushare_etf_basic_rows_discarded",
                discarded_rows=discarded,
                returned_rows=listings.height,
            )
        return listings

    def _with_delisting_dates(self, listings: pl.DataFrame) -> pl.DataFrame:
        """Attach confirmed exit dates to the exact retired exchange listings."""
        fields = ("ts_code", "list_date", "delist_date", "status", "market")
        try:
            funds = self._client.query(
                api_name="fund_basic", fields=",".join(fields), market="E", status="D"
            )
        except (DataSourceError, RetryError) as exc:
            logger.warning(
                "ETF delisting dates unavailable from fund_basic",
                event="tushare_etf_delisting_dates_unavailable",
                error_type=type(exc).__name__,
            )
            return listings.with_columns(
                pl.lit(None, dtype=pl.Date).alias("delist_date")
            )
        if funds.is_empty() or not set(fields) <= set(funds.columns):
            return listings.with_columns(
                pl.lit(None, dtype=pl.Date).alias("delist_date")
            )
        identity = ["source_ticker", "list_date", "list_status"]
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        dates = (
            funds.filter(
                pl.col("status").cast(pl.String) == "D",
                pl.col("market").cast(pl.String) == "E",
            )
            .select(
                pl.col("ts_code").cast(pl.String).alias("source_ticker"),
                pl.lit("D").alias("list_status"),
                pl.col("list_date", "delist_date")
                .cast(pl.String)
                .str.to_date("%Y%m%d", strict=False),
            )
            .unique()
            .filter(
                pl.len().over(identity) == 1,
                pl.col("delist_date") > pl.col("list_date"),
                pl.col("delist_date") <= today,
            )
        )
        return listings.join(
            dates, on=identity, how="left", validate="m:1", maintain_order="left"
        )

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

        classified = self._filter_non_etf_rows(response, trade_date=trade_date)
        return TushareDataTransformer.transform_daily_ohlcv(classified, "etf_daily")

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
        aliases: dict[str, str | None] = {}
        if (
            trade_date is not None
            and response.select(ticker.str.ends_with(".OF").any()).item()
        ):
            # These rows may contradict the cached exchange roster. Preserve the
            # actual reference response in the same unit as the market quotes.
            reference = self._fetch_etf_basic()
            listings = exchange_listings(reference).filter(
                pl.col("list_date") <= date.fromisoformat(trade_date)
            )
            universe = listing_tickers(listings)
            aliases = venue_aliases(reference, listings, universe)
        else:
            universe = self._load_etf_universe()
        if trade_date is None:
            kept = response.filter(ticker.is_in(universe).fill_null(False))
            if dropped := response.height - kept.height:
                logger.warning(
                    "Fund response returned rows outside the ETF roster",
                    event="tushare_etf_daily_non_etf_dropped",
                    dropped_rows=dropped,
                )
            return kept

        classified = classify_market_quotes(
            response, trade_date=trade_date, universe=universe, aliases=aliases
        )
        kept, unresolved = classified.quotes, classified.unresolved
        logger.info(
            "ETF daily market response scope",
            event="tushare_etf_daily_market_scope",
            trade_date=trade_date,
            raw_rows=response.height,
            etf_rows=kept.height,
            out_of_scope_rows=classified.out_of_scope_rows,
            duplicate_alias_rows=classified.duplicate_alias_rows,
            unresolved_rows=unresolved.height,
        )
        if not unresolved.is_empty():
            # Discard the cached roster so the next repair can observe additions.
            self._etf_universe = None
            codes = unresolved["ts_code"].unique().sort().head(20).to_list()
            raise SourceFetchError(
                message=(
                    f"{trade_date} ETF coverage pending: {response.height} raw rows, "
                    f"{kept.height} ETF rows, {unresolved.height} unresolved rows "
                    f"({codes})."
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

            response = self._filter_non_etf_rows(response, trade_date=trade_date)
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
        从 etf_share_size 取沪深日份额，支持市场单日和标的区间。

        份额业务日沿响应 trade_date，可知日取完整响应实际收到的上海日期。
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
        with tushare_fetch_error_handler("fund_share", "etf_share_size"):
            params: dict[str, str] = {
                "api_name": "etf_share_size",
                "fields": "ts_code,trade_date,total_share,exchange",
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
                    dataset="etf_share_size",
                )
            if not response.is_empty():
                observed_on = datetime.now(ZoneInfo("Asia/Shanghai")).date()
                response = response.with_columns(
                    pl.lit(observed_on).alias("knowledge_date")
                )
            result = TushareDataTransformer.transform(
                response, "fund_share", FUND_SHARE_MAPPING
            )
        result = _listed_fund_shares(result, market_day)
        Metrics.data_records.add(
            len(result),
            {"source": "tushare", "dataset": "fund_share", "status": "success"},
        )
        return result

    @traced("source.tushare.fetch_etf_limit")
    def fetch_etf_limit(
        self,
        *,
        trade_date: str | None = None,
        ts_code: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """Fetch official exchange ETF price limits (``etf_limit``, 2019-06-26+)."""
        schema: dict[str, pl.DataType | type[pl.DataType]] = {
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "pre_close": pl.Float64,
            "up_limit": pl.Float64,
            "down_limit": pl.Float64,
        }
        params: dict[str, str] = {
            "api_name": "etf_limit",
            "fields": "ts_code,trade_date,pre_close,up_limit,down_limit",
        }
        if trade_date:
            params["trade_date"] = trade_date.replace("-", "")
        if ts_code:
            params["ts_code"] = ts_code
        if start_date:
            params["start_date"] = start_date.replace("-", "")
        if end_date:
            params["end_date"] = end_date.replace("-", "")

        with tushare_fetch_error_handler("etf_limit", "etf_limit"):
            raw = self._client.query(**params)
        if raw.is_empty():
            return pl.DataFrame(schema=schema)
        return raw.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            pl.col("trade_date")
            .cast(pl.String)
            .str.replace_all("-", "")
            .str.slice(0, 8)
            .str.to_date("%Y%m%d", strict=False)
            .alias("trade_date"),
            (
                pl.col("pre_close").cast(pl.Float64, strict=False).alias("pre_close")
                if "pre_close" in raw.columns
                else pl.lit(None, dtype=pl.Float64).alias("pre_close")
            ),
            (
                pl.col("up_limit").cast(pl.Float64, strict=False).alias("up_limit")
                if "up_limit" in raw.columns
                else pl.lit(None, dtype=pl.Float64).alias("up_limit")
            ),
            (
                pl.col("down_limit").cast(pl.Float64, strict=False).alias("down_limit")
                if "down_limit" in raw.columns
                else pl.lit(None, dtype=pl.Float64).alias("down_limit")
            ),
        ).drop_nulls(subset=["ts_code", "trade_date"])
