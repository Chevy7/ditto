"""
Authoritative Lake v2 dividend resolution & ruling table (local-208 D2, D7, D8).

Tushare ``dividend`` stores multiple rows per ``(instrument_id, ex_date)``
(pre-announcements, duplicate proposal/resolution announcements, same-day annual
+ Q1 distributions, special dividends whose ``end_date == ann_date``,
share-class differential payouts, reorganization share transfers, and upstream
unit/omission defects).

Per ``local-208`` D1–D8, the lake retains all distinct upstream rows on a
10-column PK, and all operational consumers (backtest, Track 2, alerts,
calendar) share :func:`resolve_implemented_dividends`:

1. Filter to implemented stages (``div_proc.strip() in {"实施", "特别分红实施"}``).
2. Group by ``(instrument_id, ex_date)``.
3. Check the explicit announcement-backed :data:`DIVIDEND_RULINGS` table first
   (overrides, non-dividend exclusions, unverified pending exclusions, and
   missing-upstream injections).
4. Otherwise deduplicate rows with equal ``(cash_div_tax, stk_div)`` within
   ``1e-6``; if distinct reporting periods (``end_date``) remain with no
   special-dividend ambiguity, sum them; if ambiguous (same ``end_date`` or
   special-dividend shape without a ruling), exclude and report in
   ``unresolved_conflicts`` (fail-closed, never guess).
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final, Literal, Protocol

import polars as pl
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import ReferenceReaderPort, default_cn_equity_par_value
from ditto_platform.foundation import logger

_NONHOLDER_JSON_PATH: Final[Path] = Path(__file__).with_name(
    "nonholder_distributions.json"
)

__all__ = [
    "AMOUNT_DEDUP_TOLERANCE",
    "DIVIDEND_RULINGS",
    "IMPLEMENTED_DIV_PROCS",
    "DividendRuling",
    "DividendUnresolvedConflict",
    "ImplementedDividendRecord",
    "ResolvedDividendsResult",
    "annotate_raw_dividends",
    "load_implemented_statutory_dividends",
    "resolve_implemented_dividends",
]

IMPLEMENTED_DIV_PROCS: Final[frozenset[str]] = frozenset({"实施", "特别分红实施"})
AMOUNT_DEDUP_TOLERANCE: Final[float] = 1e-6
_ISO_DATE_LEN: Final[int] = 10
_COMPACT_DATE_LEN: Final[int] = 8


class _ClockLike(Protocol):
    @property
    def as_of_date(self) -> date: ...

    @property
    def phase(self) -> str: ...


@dataclass(frozen=True, slots=True)
class DividendRuling:
    """Explicit announcement-backed ruling for one ``(ts_code, ex_date)`` event."""

    ticker: str
    ex_date: date
    action: Literal[
        "override",
        "exclude_non_dividend",
        "exclude_unruled",
        "inject_missing",
    ]
    cash_div_tax: float = 0.0
    stk_div: float = 0.0
    stk_bo_rate: float | None = None
    stk_co_rate: float | None = None
    imp_ann_date: date | None = None
    record_date: date | None = None
    pay_date: date | None = None
    basis: str = ""
    notice_url: str = ""


@dataclass(frozen=True, slots=True)
class DividendUnresolvedConflict:
    """Ambiguous or unverified dividend group excluded fail-closed."""

    instrument_id: int
    ticker: str
    ex_date: date
    reason: str
    row_count: int


@dataclass(frozen=True, slots=True)
class ResolvedDividendsResult:
    """Resolved implemented dividends (1 row per ``(instrument_id, ex_date)``)."""

    frame: pl.DataFrame
    unresolved_conflicts: tuple[DividendUnresolvedConflict, ...]


_RESOLVED_SCHEMA: Final[dict[str, pl.DataType | type[pl.DataType]]] = {
    "instrument_id": pl.Int64,
    "ticker": pl.String,
    "ann_date": pl.Date,
    "imp_ann_date": pl.Date,
    "ex_date": pl.Date,
    "record_date": pl.Date,
    "pay_date": pl.Date,
    "cash_div_per_share_pretax": pl.Float64,
    "stock_div_per_share": pl.Float64,
    "bonus_share_ratio": pl.Float64,
    "transfer_share_ratio": pl.Float64,
    "share_listing_date": pl.Date,
    "stage": pl.String,
    "resolution_source": pl.String,
    "ruling_basis": pl.String,
}


def _build_ruling_table() -> dict[tuple[str, date], DividendRuling]:
    entries: tuple[DividendRuling, ...] = (
        # --- 1. local-208 D2: Component + Total groups (do NOT sum) ---
        DividendRuling(
            ticker="601088.SH",
            ex_date=date(2017, 7, 10),
            action="override",
            cash_div_tax=2.97,
            basis=(
                "中国神华 2016 年度末期 0.46 + 特别股息 2.51 = 合计 2.9"
                "7(两行=分项+合计)"
            ),
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2017-07-03/1203675941.PDF"
            ),
        ),
        DividendRuling(
            ticker="601601.SH",
            ex_date=date(2021, 6, 30),
            action="override",
            cash_div_tax=1.30,
            basis=(
                "中国太保 2020 年度 1.20 + 30 周年特别股利 0.10 = 合计 "
                "1.30(两行=分项+合计)"
            ),
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2021-06-22/1210302625.PDF"
            ),
        ),
        DividendRuling(
            ticker="600188.SH",
            ex_date=date(2022, 7, 14),
            action="override",
            cash_div_tax=2.00,
            basis="兖矿能源 2021 年度 1.60 + 特别股息 0.40 = 合计 2.00(两行=分项+合计)",
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2022-07-08/1213984600.PDF"
            ),
        ),
        DividendRuling(
            ticker="002352.SZ",
            ex_date=date(2024, 11, 7),
            action="override",
            cash_div_tax=1.40,
            basis=(
                "顺丰控股 2024 中期 0.40 + 特别分红 1.00 = 合计 1.40(三行=两分项+合计)"
            ),
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2024-10-31/1221573964.PDF"
            ),
        ),
        DividendRuling(
            ticker="600803.SH",
            ex_date=date(2025, 7, 22),
            action="override",
            cash_div_tax=1.03,
            basis="新奥股份 2024 年度 0.81 + 特别派息 0.22 = 合计 1.03(两行=分项+合计)",
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2025-07-16/1224176257.PDF"
            ),
        ),
        # --- 2. local-208 D2: Special-dividend additive groups ---
        DividendRuling(
            ticker="600188.SH",
            ex_date=date(2023, 7, 17),
            action="override",
            cash_div_tax=4.30,
            stk_div=0.5,
            stk_bo_rate=0.5,
            stk_co_rate=0.0,
            basis="兖矿能源 2022 年度 3.07 + 特别股息 1.23 = 4.30 + 红股 0.5",
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2023-07-10/1217254673.PDF"
            ),
        ),
        DividendRuling(
            ticker="603259.SH",
            ex_date=date(2025, 5, 21),
            action="override",
            cash_div_tax=1.33169,
            basis="药明康德 2024 年度 0.98169 + 2025 特别分红 0.35 = 1.33169",
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2025-05-15/1223543249.PDF"
            ),
        ),
        DividendRuling(
            ticker="601898.SH",
            ex_date=date(2024, 8, 20),
            action="override",
            cash_div_tax=0.555,
            basis="中煤能源 2023 年度 0.442 + 特别分红实施 0.113 = 0.555",
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2024-08-13/1220848913.PDF"
            ),
        ),
        DividendRuling(
            ticker="601828.SH",
            ex_date=date(2023, 7, 24),
            action="override",
            cash_div_tax=0.08,
            basis="美凯龙 2022 年度 0.034 + 特别分红实施 0.046 = 0.08",
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2023-07-18/1217315307.PDF"
            ),
        ),
        # --- 3. local-208 D2: Share-class differential payouts ---
        DividendRuling(
            ticker="600317.SH",
            ex_date=date(2014, 6, 16),
            action="override",
            cash_div_tax=0.529,
            stk_div=2.0,
            stk_bo_rate=0.0,
            stk_co_rate=2.0,
            basis=(
                "营口港 2013 年度重组前股份每 10 股派 5.29 元转增 20 股"
                "(v1 + local-208 裁决)"
            ),
            notice_url="http://static.cninfo.com.cn/finalpage/2014-06-10/64119683.PDF",
        ),
        DividendRuling(
            ticker="600989.SH",
            ex_date=date(2024, 7, 24),
            action="override",
            cash_div_tax=0.3158,
            basis="宝丰能源 2023 年度差异化分红: 中小股东 0.3158 元/股",
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2024-07-18/1220664181.PDF"
            ),
        ),
        DividendRuling(
            ticker="300325.SZ",
            ex_date=date(2016, 6, 16),
            action="exclude_unruled",
            basis=(
                "local-208 D2: 德威新材 2015 年度两档(0.04 vs 0.03937),"
                " 读公告确认前按第 4 条不计入并标记"
            ),
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2016-06-07/1202360734.PDF"
            ),
        ),
        # --- 4. local-208 D2: Upstream Tushare errors (3 groups, 6 events) ---
        DividendRuling(
            ticker="601318.SH",
            ex_date=date(2018, 6, 7),
            action="override",
            cash_div_tax=1.20,
            basis="中国平安 2017 年度 1.00 + 特别 0.20 = 1.20(Tushare 两行错记为 0.20)",
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2018-05-31/1205017466.PDF"
            ),
        ),
        DividendRuling(
            ticker="689009.SH",
            ex_date=date(2024, 5, 24),
            action="override",
            cash_div_tax=0.2835,
            basis=(
                "九号公司 CDR 每份实付 0.2835 元(Tushare 错按基础股放大 10 倍为 2.835)"
            ),
        ),
        DividendRuling(
            ticker="689009.SH",
            ex_date=date(2025, 6, 13),
            action="override",
            cash_div_tax=1.131,
            basis=(
                "九号公司 CDR 每份实付 1.131 元(Tushare 错按基础股放大 10 倍为 11.31)"
            ),
        ),
        DividendRuling(
            ticker="689009.SH",
            ex_date=date(2025, 10, 31),
            action="override",
            cash_div_tax=0.42073,
            basis=(
                "九号公司 CDR 每份实付 0.42073 元(Tushare 错按基础股放"
                "大 10 倍为 4.2073)"
            ),
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2025-10-25/1224734271.PDF"
            ),
        ),
        DividendRuling(
            ticker="689009.SH",
            ex_date=date(2026, 8, 7),
            action="override",
            cash_div_tax=1.23852,
            basis=(
                "九号公司 CDR 每份实付 1.23852 元(Tushare 错按基础股放"
                "大 10 倍为 12.3852)"
            ),
        ),
        DividendRuling(
            ticker="600989.SH",
            ex_date=date(2021, 5, 20),
            action="override",
            cash_div_tax=0.32091,
            basis=(
                "宝丰能源 2020 年度无限售股股东 0.32091 元/股(Tushare "
                "只留限售股 0.26472)"
            ),
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2021-05-12/1209953094.PDF"
            ),
        ),
        DividendRuling(
            ticker="001323.SZ",
            ex_date=date(2025, 6, 9),
            action="inject_missing",
            cash_div_tax=1.0,
            stk_div=0.0,
            imp_ann_date=date(2025, 6, 3),
            record_date=date(2025, 6, 6),
            pay_date=date(2025, 6, 9),
            basis=(
                "慕思股份 2024 年度每 10 股派 10 元(Tushare 整笔缺失, "
                "公告+Fuyao+TDX 三源印证)"
            ),
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2025-06-03/1223733350.PDF"
            ),
        ),
        # --- 5. local-208 D8: 14 Tushare-larger stk_div discrepancies ---
        DividendRuling(
            ticker="000525.SZ",
            ex_date=date(2024, 11, 18),
            action="override",
            cash_div_tax=0.0,
            stk_div=0.494143,
            stk_co_rate=0.494143,
            basis="D8 红太阳重整转增: 原股东实得 0.494143(Tushare 方案总比例 1.235)",
        ),
        DividendRuling(
            ticker="000615.SZ",
            ex_date=date(2025, 12, 29),
            action="override",
            cash_div_tax=0.0,
            stk_div=0.1,
            stk_co_rate=0.1,
            basis=(
                "D2/D8 奥园美谷重整转增: 非现金分红, 原股东每 10 股转增"
                " 1 股(0.10, Tushare 1.34278)"
            ),
            notice_url=(
                "http://static.cninfo.com.cn/finalpage/2025-12-23/1224892490.PDF"
            ),
        ),
        DividendRuling(
            ticker="000981.SZ",
            ex_date=date(2022, 2, 25),
            action="override",
            cash_div_tax=0.0,
            stk_div=1.229118,
            stk_co_rate=1.229118,
            basis="D8 山子高科重整转增: 原股东实得 1.229118(Tushare 1.482)",
        ),
        DividendRuling(
            ticker="002323.SZ",
            ex_date=date(2022, 1, 6),
            action="override",
            cash_div_tax=0.0,
            stk_div=1.226058,
            stk_co_rate=1.226058,
            basis="D8 *ST雅博重整转增: 原股东实得 1.226058(Tushare 1.844)",
        ),
        DividendRuling(
            ticker="300582.SZ",
            ex_date=date(2021, 5, 17),
            action="override",
            cash_div_tax=0.119,
            stk_div=0.498949,
            basis=(
                "D8 300582.SZ 2021-05-17 送转比例以 TDX 原股东实得 0.49"
                "8949 为准(Tushare 0.5)"
            ),
        ),
        DividendRuling(
            ticker="300639.SZ",
            ex_date=date(2022, 4, 29),
            action="override",
            cash_div_tax=0.35,
            stk_div=0.495493,
            basis=(
                "D8 300639.SZ 2022-04-29 送转比例以 TDX 原股东实得 0.49"
                "5493 为准(Tushare 0.5)"
            ),
        ),
        DividendRuling(
            ticker="300723.SZ",
            ex_date=date(2021, 4, 29),
            action="override",
            cash_div_tax=0.25,
            stk_div=0.784484,
            basis=(
                "D8 300723.SZ 2021-04-29 送转比例以 TDX 原股东实得 0.78"
                "4484 为准(Tushare 0.8)"
            ),
        ),
        DividendRuling(
            ticker="600145.SH",
            ex_date=date(2016, 3, 18),
            action="override",
            cash_div_tax=0.0,
            stk_div=0.3,
            stk_co_rate=0.3,
            basis=(
                "D8/v1 退新亿重整转增: 原股东实得每 10 股转 3 股(0.30, Tushare 2.948)"
            ),
        ),
        DividendRuling(
            ticker="600179.SH",
            ex_date=date(2020, 12, 7),
            action="override",
            cash_div_tax=0.0,
            stk_div=0.358517,
            stk_co_rate=0.358517,
            basis="D8 安通控股重整转增: 原股东实得 0.358517(Tushare 1.935)",
        ),
        DividendRuling(
            ticker="600515.SH",
            ex_date=date(2021, 12, 22),
            action="override",
            cash_div_tax=0.0,
            stk_div=0.74775,
            stk_co_rate=0.74775,
            basis="D8 海南机场重整转增: 原股东实得 0.74775(Tushare 1.92387)",
        ),
        DividendRuling(
            ticker="600518.SH",
            ex_date=date(2021, 12, 15),
            action="override",
            cash_div_tax=0.0,
            stk_div=0.58,
            stk_co_rate=0.58,
            basis="D8 康美药业重整转增: 原股东实得 0.58(Tushare 1.8)",
        ),
        DividendRuling(
            ticker="600725.SH",
            ex_date=date(2016, 12, 28),
            action="override",
            cash_div_tax=0.0,
            stk_div=0.7,
            stk_co_rate=0.7,
            basis="D8 云维股份重整转增: 原股东实得 0.70(Tushare 1.0)",
        ),
        DividendRuling(
            ticker="603007.SH",
            ex_date=date(2024, 12, 26),
            action="override",
            cash_div_tax=0.0,
            stk_div=0.155346,
            stk_co_rate=0.155346,
            basis="D8 顺景科技重整转增: 原股东实得 0.155346(Tushare 1.155346)",
        ),
        DividendRuling(
            ticker="920227.BJ",
            ex_date=date(2017, 8, 29),
            action="override",
            cash_div_tax=0.0,
            stk_div=3.28571,
            basis=(
                "D8 920227.BJ 2017-08-29 送转比例以 TDX 3.28571 为准(Tu"
                "share 3.28571429)"
            ),
        ),
        # --- 6. local-208 D8: 7 Tushare-smaller stk_div events (exclude unruled) ---
        DividendRuling(
            ticker="920021.BJ",
            ex_date=date(2021, 11, 5),
            action="exclude_unruled",
            basis=(
                "D8 Tushare 送转比例小于 TDX(0.5147058 vs 0.51471), 读"
                "公告前不计入并标记"
            ),
        ),
        DividendRuling(
            ticker="920190.BJ",
            ex_date=date(2020, 1, 8),
            action="exclude_unruled",
            basis=(
                "D8 Tushare 送转比例小于 TDX(1.3572553 vs 1.35726), 读"
                "公告前不计入并标记"
            ),
        ),
        DividendRuling(
            ticker="920247.BJ",
            ex_date=date(2019, 5, 29),
            action="exclude_unruled",
            basis=(
                "D8 Tushare 送转比例小于 TDX(0.6756757 vs 0.67568), 读"
                "公告前不计入并标记"
            ),
        ),
        DividendRuling(
            ticker="920252.BJ",
            ex_date=date(2019, 6, 3),
            action="exclude_unruled",
            basis=(
                "D8 Tushare 送转比例小于 TDX(0.2258789 vs 0.22588), 读"
                "公告前不计入并标记"
            ),
        ),
        DividendRuling(
            ticker="920252.BJ",
            ex_date=date(2020, 6, 15),
            action="exclude_unruled",
            basis=(
                "D8 Tushare 送转比例小于 TDX(0.3727883 vs 0.37279), 读"
                "公告前不计入并标记"
            ),
        ),
        DividendRuling(
            ticker="920252.BJ",
            ex_date=date(2021, 5, 31),
            action="exclude_unruled",
            basis=(
                "D8 Tushare 送转比例小于 TDX(0.5555556 vs 0.55556), 读"
                "公告前不计入并标记"
            ),
        ),
        DividendRuling(
            ticker="920925.BJ",
            ex_date=date(2019, 7, 2),
            action="exclude_unruled",
            basis=(
                "D8 Tushare 送转比例小于 TDX(3.738126 vs 3.73813), 读公告前不计入并标记"
            ),
        ),
        # --- 7. Migrated v1 verified rulings (local-030 / local-033 / local-050) ---
        DividendRuling(
            ticker="600600.SH",
            ex_date=date(2023, 7, 14),
            action="override",
            cash_div_tax=1.8,
            basis="v1 迁移: 青岛啤酒 2023-07-14 合并终版 1.8(0.5 变体已修订合并)",
        ),
        DividendRuling(
            ticker="600803.SH",
            ex_date=date(2024, 8, 1),
            action="override",
            cash_div_tax=0.91,
            basis="v1 迁移: 新奥股份 2024-08-01 终版 0.91(0.66 为公告修订撤回)",
        ),
        DividendRuling(
            ticker="002709.SZ",
            ex_date=date(2026, 4, 29),
            action="override",
            cash_div_tax=0.3,
            basis="v1 迁移: 天赐材料 2026-04-29 终版 0.3(0.1 为公告修订撤回)",
        ),
        DividendRuling(
            ticker="600007.SH",
            ex_date=date(2024, 6, 24),
            action="override",
            cash_div_tax=1.3,
            basis="v1 迁移: 中国国贸 2024-06-24 终版 1.3(0.8 为预案修订撤回)",
        ),
        DividendRuling(
            ticker="300750.SZ",
            ex_date=date(2025, 4, 22),
            action="override",
            cash_div_tax=4.553,
            basis="v1 迁移: 宁德时代 2025-04-22 终版 4.553(2.24 为预案修订撤回)",
        ),
        DividendRuling(
            ticker="000738.SZ",
            ex_date=date(2013, 6, 14),
            action="override",
            cash_div_tax=0.062,
            basis=(
                "v1 迁移(local-050): 航发控制 2012 年度 0.021 + 2013 中期 0.041 = 0.062"
            ),
        ),
        DividendRuling(
            ticker="000520.SZ",
            ex_date=date(2014, 7, 31),
            action="exclude_non_dividend",
            basis="v1 迁移: 长航凤凰重整转增不向原股东分配, 非分红",
        ),
        DividendRuling(
            ticker="000409.SZ",
            ex_date=date(2018, 8, 3),
            action="exclude_non_dividend",
            basis="v1 迁移: *ST地矿重组业绩补偿定向赠与过户, 非分红",
        ),
        DividendRuling(
            ticker="600074.SH",
            ex_date=date(2014, 1, 6),
            action="exclude_non_dividend",
            basis="v1 迁移: *ST中达重整转增划入管理人专户, 原股东未获分配",
        ),
        DividendRuling(
            ticker="000972.SZ",
            ex_date=date(2013, 2, 25),
            action="exclude_non_dividend",
            basis="v1 迁移: 新中基重整转增定向给债权人与投资人, 原股东无分配",
        ),
        DividendRuling(
            ticker="600817.SH",
            ex_date=date(2013, 2, 8),
            action="exclude_non_dividend",
            basis="v1 迁移: ST宏盛重整转增全数划转管理人, 原股东无新增权益",
        ),
        DividendRuling(
            ticker="002015.SZ",
            ex_date=date(2015, 6, 26),
            action="exclude_non_dividend",
            basis="v1 迁移: 霞客环保重整全数转增至管理人, 原股东股数不变",
        ),
        # --- 8. local-033 v1 non-holder exclusions & verified overrides ---
        DividendRuling(
            ticker="000912.SZ",
            ex_date=date(2018, 7, 30),
            action="exclude_non_dividend",
            basis="v1 local-033: 泸天化重整转增不向原股东分配, 非分红",
        ),
        DividendRuling(
            ticker="002219.SZ",
            ex_date=date(2022, 6, 23),
            action="exclude_non_dividend",
            basis="v1 local-033: 恒康医疗重整转增原股东分配为 0, 非分红",
        ),
        DividendRuling(
            ticker="002260.SZ",
            ex_date=date(2020, 9, 25),
            action="exclude_non_dividend",
            basis="v1 local-033: 德奥通航重整转增不向原股东分配, 非分红",
        ),
        DividendRuling(
            ticker="002309.SZ",
            ex_date=date(2024, 12, 24),
            action="exclude_non_dividend",
            basis="v1 local-033: 中利集团重整转增不向原股东分配, 非分红",
        ),
        DividendRuling(
            ticker="300116.SZ",
            ex_date=date(2020, 4, 1),
            action="exclude_non_dividend",
            basis="v1 local-033: 坚瑞沃能重整转增不向原股东分配, 非分红",
        ),
        DividendRuling(
            ticker="300362.SZ",
            ex_date=date(2021, 6, 15),
            action="exclude_non_dividend",
            basis="v1 local-033: 天翔环境重整转增不向原股东分配, 非分红",
        ),
        DividendRuling(
            ticker="000155.SZ",
            ex_date=date(2016, 12, 14),
            action="exclude_non_dividend",
            basis="v1 local-033: 川化股份重整转增不向原股东分配, 非分红",
        ),
        DividendRuling(
            ticker="603883.SH",
            ex_date=date(2024, 6, 27),
            action="override",
            cash_div_tax=0.66,
            stk_div=0.3,
            stk_bo_rate=0.0,
            stk_co_rate=0.3,
            basis="v1 local-033: 老百姓 0.50 基础 + 0.16 特别 = 0.66 + 转增 0.3",
        ),
    )
    table: dict[tuple[str, date], DividendRuling] = {}
    if _NONHOLDER_JSON_PATH.is_file():
        raw_items = json.loads(_NONHOLDER_JSON_PATH.read_text(encoding="utf-8"))
        for item in raw_items:
            ts_code = str(item["source_ticker"]).strip().upper()
            ex_d = date.fromisoformat(str(item["ex_date"]))
            meta = item.get("nonholder_distribution") or {}
            table[(ts_code, ex_d)] = DividendRuling(
                ticker=ts_code,
                ex_date=ex_d,
                action="exclude_non_dividend",
                basis=f"v1 nonholder_distributions: {item.get('basis', '')}",
                notice_url=str(meta.get("notice_url") or ""),
            )
    for ruling in entries:
        table[(ruling.ticker, ruling.ex_date)] = ruling
    return table


DIVIDEND_RULINGS: Final[dict[tuple[str, date], DividendRuling]] = _build_ruling_table()


def _as_float(val: object) -> float:
    if val is None or isinstance(val, bool):
        return 0.0
    if isinstance(val, (int, float)):
        num = float(val)
        return num if math.isfinite(num) else 0.0
    try:
        num = float(str(val))
    except ValueError:
        return 0.0
    return num if math.isfinite(num) else 0.0


def _as_date(val: object) -> date | None:
    if isinstance(val, date):
        return val
    if val is None:
        return None
    text = str(val).strip()
    if len(text) >= _ISO_DATE_LEN:
        try:
            return date.fromisoformat(text[:_ISO_DATE_LEN])
        except ValueError:
            return None
    if len(text) == _COMPACT_DATE_LEN and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    return None


def _latest_date(rows: Sequence[dict[str, object]], col: str) -> date | None:
    dates = [d for r in rows if (d := _as_date(r.get(col))) is not None]
    return max(dates) if dates else None


def _amount_tuple(row: dict[str, object]) -> tuple[float, float]:
    cash = _as_float(row.get("cash_div_per_share_pretax"))
    if cash == 0.0 and "cash_div" in row:
        cash = _as_float(row.get("cash_div"))
    stk = _as_float(row.get("stock_div_per_share"))
    return cash, stk


def _amounts_equal(a: tuple[float, float], b: tuple[float, float]) -> bool:
    return (
        abs(a[0] - b[0]) <= AMOUNT_DEDUP_TOLERANCE
        and abs(a[1] - b[1]) <= AMOUNT_DEDUP_TOLERANCE
    )


def _deduplicate_same_amount_rows(
    rows: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Collapse rows sharing the same ``(cash_div_tax, stk_div)`` within 1e-6."""
    ordered = sorted(
        rows,
        key=lambda r: (
            _as_date(r.get("imp_ann_date")) or date.min,
            _as_date(r.get("ann_date")) or date.min,
            _as_date(r.get("record_date")) or date.min,
        ),
    )
    clusters: list[tuple[tuple[float, float], dict[str, object]]] = []
    for row in ordered:
        amt = _amount_tuple(row)
        matched_idx: int | None = None
        for idx, (rep_amt, _) in enumerate(clusters):
            if _amounts_equal(amt, rep_amt):
                matched_idx = idx
                break
        if matched_idx is not None:
            # Keep the latest announcement row as representative for this amount.
            clusters[matched_idx] = (amt, row)
        else:
            clusters.append((amt, row))
    return [rep for _, rep in clusters]


def _has_special_dividend_shape(rows: Sequence[dict[str, object]]) -> bool:
    for row in rows:
        proc = str(row.get("stage") or "").strip()
        if proc == "特别分红实施":
            return True
        end_d = _as_date(row.get("period_end_date"))
        ann_d = _as_date(row.get("ann_date"))
        if end_d is not None and ann_d is not None and end_d == ann_d:
            return True
    return False


@dataclass(frozen=True, slots=True)
class _ResolvedAmounts:
    cash_div_per_share_pretax: float
    stock_div_per_share: float
    bonus_share_ratio: float | None
    transfer_share_ratio: float | None
    resolution_source: str
    ruling_basis: str = ""
    override_imp_ann: date | None = None
    override_record: date | None = None
    override_pay: date | None = None


def _opt_float(row: dict[str, object], key: str) -> float | None:
    return _as_float(row.get(key)) if row.get(key) is not None else None


def _build_resolved_row(
    *,
    iid: int,
    ticker: str,
    ex_date: date,
    rows: Sequence[dict[str, object]],
    amounts: _ResolvedAmounts,
) -> dict[str, object]:
    imp_ann = amounts.override_imp_ann or _latest_date(rows, "imp_ann_date")
    ann_d = _latest_date(rows, "ann_date") or imp_ann
    record_d = amounts.override_record or _latest_date(rows, "record_date")
    pay_d = amounts.override_pay or _latest_date(rows, "pay_date")
    listing_d = _latest_date(rows, "share_listing_date")
    return {
        "instrument_id": iid,
        "ticker": ticker,
        "ann_date": ann_d,
        "imp_ann_date": imp_ann,
        "ex_date": ex_date,
        "record_date": record_d,
        "pay_date": pay_d,
        "cash_div_per_share_pretax": float(amounts.cash_div_per_share_pretax),
        "stock_div_per_share": float(amounts.stock_div_per_share),
        "bonus_share_ratio": amounts.bonus_share_ratio,
        "transfer_share_ratio": amounts.transfer_share_ratio,
        "share_listing_date": listing_d,
        "stage": "实施",
        "resolution_source": amounts.resolution_source,
        "ruling_basis": amounts.ruling_basis,
    }


def _clock_slot(day: date, phase: str) -> tuple[date, int]:
    return (day, 0 if phase == "PRE_OPEN" else 1)


def _is_ruling_visible(
    ruling: DividendRuling,
    *,
    clock: _ClockLike | None,
    reference_store: ReferenceReaderPort | None,
) -> bool:
    """Fail-closed PIT visibility check for ``inject_missing`` rulings."""
    if clock is None:
        return False
    know_date = ruling.imp_ann_date or ruling.ex_date
    clock_key = _clock_slot(clock.as_of_date, clock.phase)
    if reference_store is not None:
        try:
            is_open = reference_store.is_trading_day(know_date)
            slot = (
                _clock_slot(know_date, "POST_CLOSE")
                if is_open
                else _clock_slot(
                    reference_store.next_trading_day(know_date), "PRE_OPEN"
                )
            )
        except LookupError:
            return False
        return slot <= clock_key
    return _clock_slot(know_date, "POST_CLOSE") <= clock_key


def _resolve_with_ruling(
    *,
    iid: int,
    ticker: str,
    ex_date: date,
    rows: Sequence[dict[str, object]],
    ruling: DividendRuling,
) -> tuple[dict[str, object] | None, DividendUnresolvedConflict | None]:
    if ruling.action == "exclude_non_dividend":
        return None, None
    if ruling.action == "exclude_unruled":
        return None, DividendUnresolvedConflict(
            instrument_id=iid,
            ticker=ticker,
            ex_date=ex_date,
            reason=ruling.basis or "excluded_pending_ruling",
            row_count=len(rows),
        )
    bo_rate = (
        ruling.stk_bo_rate
        if ruling.stk_bo_rate is not None
        else _opt_float(rows[-1], "bonus_share_ratio")
    )
    co_rate = (
        ruling.stk_co_rate
        if ruling.stk_co_rate is not None
        else _opt_float(rows[-1], "transfer_share_ratio")
    )
    return (
        _build_resolved_row(
            iid=iid,
            ticker=ticker,
            ex_date=ex_date,
            rows=rows,
            amounts=_ResolvedAmounts(
                cash_div_per_share_pretax=ruling.cash_div_tax,
                stock_div_per_share=ruling.stk_div,
                bonus_share_ratio=bo_rate,
                transfer_share_ratio=co_rate,
                resolution_source="ruling_override",
                ruling_basis=ruling.basis,
                override_imp_ann=ruling.imp_ann_date,
                override_record=ruling.record_date,
                override_pay=ruling.pay_date,
            ),
        ),
        None,
    )


def _resolve_unruled_group(
    *,
    iid: int,
    ticker: str,
    ex_date: date,
    rows: list[dict[str, object]],
) -> tuple[dict[str, object] | None, DividendUnresolvedConflict | None]:
    deduped = _deduplicate_same_amount_rows(rows)
    if len(deduped) == 1:
        rep = deduped[0]
        cash, stk = _amount_tuple(rep)
        return (
            _build_resolved_row(
                iid=iid,
                ticker=ticker,
                ex_date=ex_date,
                rows=rows,
                amounts=_ResolvedAmounts(
                    cash_div_per_share_pretax=cash,
                    stock_div_per_share=stk,
                    bonus_share_ratio=_opt_float(rep, "bonus_share_ratio"),
                    transfer_share_ratio=_opt_float(rep, "transfer_share_ratio"),
                    resolution_source=(
                        "single" if len(rows) == 1 else "dedup_same_amount"
                    ),
                ),
            ),
            None,
        )

    # Rule 3 allows summing ONLY when distinct-amount rows carry distinct non-null
    # period_end_date periods with no special-dividend or pure-stock-transfer ambiguity;
    # otherwise Rule 4 fails closed (exclude & mark, never guess).
    end_dates = [_as_date(r.get("period_end_date")) for r in deduped]
    special_shape = _has_special_dividend_shape(rows)
    pure_transfer = all(
        _amount_tuple(r)[0] == 0.0 and _amount_tuple(r)[1] > 0.0 for r in deduped
    )
    if (
        any(d is None for d in end_dates)
        or len(set(end_dates)) != len(end_dates)
        or special_shape
        or pure_transfer
    ):
        if pure_transfer:
            suffix = ":pure_stock_transfer"
        elif special_shape:
            suffix = ":special_shape"
        else:
            suffix = ":same_or_missing_end_date"
        return None, DividendUnresolvedConflict(
            instrument_id=iid,
            ticker=ticker,
            ex_date=ex_date,
            reason="ambiguous_multi_row_dividend_without_ruling" + suffix,
            row_count=len(rows),
        )

    bo_vals = [
        v for r in deduped if (v := _opt_float(r, "bonus_share_ratio")) is not None
    ]
    co_vals = [
        v for r in deduped if (v := _opt_float(r, "transfer_share_ratio")) is not None
    ]
    return (
        _build_resolved_row(
            iid=iid,
            ticker=ticker,
            ex_date=ex_date,
            rows=rows,
            amounts=_ResolvedAmounts(
                cash_div_per_share_pretax=sum(_amount_tuple(r)[0] for r in deduped),
                stock_div_per_share=sum(_amount_tuple(r)[1] for r in deduped),
                bonus_share_ratio=sum(bo_vals) if bo_vals else None,
                transfer_share_ratio=sum(co_vals) if co_vals else None,
                resolution_source="sum_distinct_periods",
            ),
        ),
        None,
    )


def _group_implemented_rows(
    frame: pl.DataFrame,
) -> dict[tuple[int, date], list[dict[str, object]]]:
    if frame.is_empty() or "ex_date" not in frame.columns:
        return {}
    working = frame
    if "stage" in working.columns:
        working = working.filter(
            pl.col("stage")
            .cast(pl.String)
            .fill_null("")
            .str.strip_chars()
            .is_in(list(IMPLEMENTED_DIV_PROCS))
        )
    grouped: dict[tuple[int, date], list[dict[str, object]]] = defaultdict(list)
    for row in working.to_dicts():
        ex_d = _as_date(row.get("ex_date"))
        raw_iid = row.get("instrument_id")
        if ex_d is not None and raw_iid is not None:
            grouped[(int(raw_iid), ex_d)].append(row)
    return grouped


def _inject_missing_rulings(
    *,
    active_rulings: dict[tuple[str, date], DividendRuling],
    seen_keys: set[tuple[str, date]],
    clock: _ClockLike | None,
    reference_store: ReferenceReaderPort | None,
    instrument_ids: Sequence[int] | None,
) -> list[dict[str, object]]:
    if reference_store is None:
        return []
    allowed_ids = (
        {int(i) for i in instrument_ids} if instrument_ids is not None else None
    )
    injected: list[dict[str, object]] = []
    for (ticker, ex_d), ruling in sorted(active_rulings.items()):
        if ruling.action != "inject_missing" or (ticker, ex_d) in seen_keys:
            continue
        if not _is_ruling_visible(ruling, clock=clock, reference_store=reference_store):
            continue
        iid = reference_store.resolve_instrument_id(ticker)
        if iid is None or (allowed_ids is not None and iid not in allowed_ids):
            continue
        injected.append(
            _build_resolved_row(
                iid=iid,
                ticker=ticker,
                ex_date=ex_d,
                rows=(),
                amounts=_ResolvedAmounts(
                    cash_div_per_share_pretax=ruling.cash_div_tax,
                    stock_div_per_share=ruling.stk_div,
                    bonus_share_ratio=ruling.stk_bo_rate,
                    transfer_share_ratio=ruling.stk_co_rate,
                    resolution_source="ruling_injected",
                    ruling_basis=ruling.basis,
                    override_imp_ann=ruling.imp_ann_date,
                    override_record=ruling.record_date,
                    override_pay=ruling.pay_date,
                ),
            )
        )
    return injected


def resolve_implemented_dividends(
    frame: pl.DataFrame,
    *,
    clock: _ClockLike | None = None,
    reference_store: ReferenceReaderPort | None = None,
    instrument_ids: Sequence[int] | None = None,
    rulings: dict[tuple[str, date], DividendRuling] | None = None,
) -> ResolvedDividendsResult:
    """
    Resolve raw ``corp_dividend_events`` into one event per ``(iid, ex_date)``.

    Shared authoritative entry point for backtest, Track 2, alerts, and Markets
    Calendar (``local-208`` D2, D7, D8).
    """
    active_rulings = DIVIDEND_RULINGS if rulings is None else rulings
    resolved_rows: list[dict[str, object]] = []
    conflicts: list[DividendUnresolvedConflict] = []
    seen_keys: set[tuple[str, date]] = set()

    grouped = _group_implemented_rows(frame)
    id_to_ticker: dict[int, str] = {}
    if reference_store is not None and grouped:
        missing_ids = [
            iid
            for (iid, _ex_d), rows in grouped.items()
            if not str(rows[-1].get("ticker") or "").strip()
        ]
        if missing_ids:
            id_to_ticker = reference_store.get_tickers_by_ids(sorted(set(missing_ids)))
    for iid, ex_d in sorted(grouped):
        rows = grouped[(iid, ex_d)]
        ticker = (
            str(rows[-1].get("ticker") or id_to_ticker.get(iid) or "").strip().upper()
        )
        seen_keys.add((ticker, ex_d))
        ruling = active_rulings.get((ticker, ex_d))
        row_out, conflict = (
            _resolve_with_ruling(
                iid=iid, ticker=ticker, ex_date=ex_d, rows=rows, ruling=ruling
            )
            if ruling is not None
            else _resolve_unruled_group(iid=iid, ticker=ticker, ex_date=ex_d, rows=rows)
        )
        if row_out is not None:
            resolved_rows.append(row_out)
        if conflict is not None:
            conflicts.append(conflict)

    resolved_rows.extend(
        _inject_missing_rulings(
            active_rulings=active_rulings,
            seen_keys=seen_keys,
            clock=clock,
            reference_store=reference_store,
            instrument_ids=instrument_ids,
        )
    )

    if conflicts:
        logger.warning(
            "Excluded unresolved multi-row dividend events pending ruling",
            event="dividend_unresolved_conflicts_excluded",
            conflict_count=len(conflicts),
            sample=[
                (c.ticker, c.ex_date.isoformat(), c.reason) for c in conflicts[:10]
            ],
        )
    if not resolved_rows:
        return ResolvedDividendsResult(
            frame=pl.DataFrame(schema=_RESOLVED_SCHEMA),
            unresolved_conflicts=tuple(conflicts),
        )
    out = pl.DataFrame(resolved_rows, schema=_RESOLVED_SCHEMA).sort(
        ["instrument_id", "ex_date"]
    )
    return ResolvedDividendsResult(
        frame=out,
        unresolved_conflicts=tuple(conflicts),
    )


def annotate_raw_dividends(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Annotate raw ``corp_dividend_events`` rows for human inspection (``local-208`` D7).

    Preserves all rows verbatim while adding:
    - ``is_stage_row``: True when ``stage`` is not an implemented stage.
    - ``is_duplicate_ex_date``: True when multiple rows share
      ``(instrument_id, ex_date)``.
    """
    if frame.is_empty():
        return frame.with_columns(
            pl.lit(False, dtype=pl.Boolean).alias("is_stage_row"),
            pl.lit(False, dtype=pl.Boolean).alias("is_duplicate_ex_date"),
        )
    is_stage = (
        ~pl.col("stage")
        .cast(pl.String)
        .fill_null("")
        .str.strip_chars()
        .is_in(list(IMPLEMENTED_DIV_PROCS))
        if "stage" in frame.columns
        else pl.lit(False, dtype=pl.Boolean)
    )
    is_dup = (
        (pl.len().over(["instrument_id", "ex_date"]) > 1)
        if {"instrument_id", "ex_date"}.issubset(frame.columns)
        else pl.lit(False, dtype=pl.Boolean)
    )
    return frame.with_columns(
        is_stage.alias("is_stage_row"),
        is_dup.alias("is_duplicate_ex_date"),
    )


class _ActiveEventsQueryPort(Protocol):
    def query_active_events(
        self,
        dataset_key: str,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame: ...


@dataclass(frozen=True, slots=True)
class ImplementedDividendRecord:
    """PIT-visible implemented corporate or ETF dividend for ``(iid, ex_date)``."""

    instrument_id: int
    asset_class: Literal["stock", "etf"]
    ex_date: date
    cash_div_per_share_pretax: float
    bonus_share_ratio: float
    transfer_share_ratio: float
    par_value: float = 1.0


def _load_active_events_safe(
    lake_query: _ActiveEventsQueryPort,
    dataset_key: str,
    *,
    clock: QueryClock,
    instrument_ids: list[int] | None,
) -> pl.DataFrame:
    try:
        frame = lake_query.query_active_events(
            dataset_key,
            clock=clock,
            instrument_ids=instrument_ids,
        )
    except FileNotFoundError:
        return pl.DataFrame()
    if frame.is_empty():
        return frame
    # PIT invariant: restrict to currently active (non-superseded) versions at
    # clock BEFORE dropping cancelled rows so a T1 row cancelled/revised at T2
    # never resurrects.
    if "superseded_date" in frame.columns:
        frame = frame.filter(
            pl.col("superseded_date").is_null()
            | (pl.col("superseded_date") > clock.as_of_date)
        )
    if "is_cancelled" in frame.columns:
        frame = frame.filter(~pl.col("is_cancelled").fill_null(False))
    return frame


def _extract_stock_dividend_records(
    corp_raw: pl.DataFrame,
    *,
    clock: _ClockLike,
    reference_store: ReferenceReaderPort | None,
    instrument_ids: list[int] | None,
    ex_date_eq: date | None,
) -> list[ImplementedDividendRecord]:
    # Always invoke resolve_implemented_dividends even when corp_raw is empty so
    # announcement-backed inject_missing rulings (e.g. omitted upstream dividends)
    # are never short-circuited.
    resolved = resolve_implemented_dividends(
        corp_raw,
        clock=clock,
        reference_store=reference_store,
        instrument_ids=instrument_ids,
    ).frame
    if ex_date_eq is not None and not resolved.is_empty():
        resolved = resolved.filter(pl.col("ex_date") == ex_date_eq)
    records: list[ImplementedDividendRecord] = []
    for row in resolved.iter_rows(named=True):
        ex_d = _as_date(row.get("ex_date"))
        iid_raw = row.get("instrument_id")
        if ex_d is None or iid_raw is None:
            continue
        cash = max(0.0, _as_float(row.get("cash_div_per_share_pretax")))
        bonus = max(0.0, _as_float(row.get("bonus_share_ratio")))
        transfer = max(0.0, _as_float(row.get("transfer_share_ratio")))
        # Never coerce unsplit stock_div_per_share into taxable bonus shares:
        # only explicit bonus_share_ratio carries 1.00 CNY par-value tax base.
        stk_div = max(0.0, _as_float(row.get("stock_div_per_share")))
        if bonus == 0.0 and transfer == 0.0 and stk_div > 0.0:
            transfer = stk_div
        if cash > 0.0 or bonus > 0.0 or transfer > 0.0:
            iid_int = int(iid_raw)
            inst_row = (
                reference_store.get_instrument(iid_int)
                if reference_store is not None
                else None
            )
            par_val = (
                inst_row.par_value
                if inst_row is not None
                else default_cn_equity_par_value(
                    ticker=str(row.get("ticker") or ""),
                    asset_class="stock",
                )
            )
            records.append(
                ImplementedDividendRecord(
                    instrument_id=iid_int,
                    asset_class="stock",
                    ex_date=ex_d,
                    cash_div_per_share_pretax=cash,
                    bonus_share_ratio=bonus,
                    transfer_share_ratio=transfer,
                    par_value=par_val,
                )
            )
    return records


def _extract_etf_dividend_records(
    etf_raw: pl.DataFrame,
    *,
    ex_date_eq: date | None,
) -> list[ImplementedDividendRecord]:
    if etf_raw.is_empty():
        return []
    frame = etf_raw
    if "stage" in frame.columns:
        frame = frame.filter(
            pl.col("stage")
            .cast(pl.String)
            .fill_null("")
            .str.strip_chars()
            .is_in(list(IMPLEMENTED_DIV_PROCS))
        )
    if ex_date_eq is not None and "ex_date" in frame.columns:
        frame = frame.filter(pl.col("ex_date") == ex_date_eq)
    etf_totals: dict[tuple[int, date], float] = {}
    for row in frame.iter_rows(named=True):
        ex_d = _as_date(row.get("ex_date"))
        iid_raw = row.get("instrument_id")
        cash_u = max(0.0, _as_float(row.get("cash_div_per_unit")))
        if ex_d is not None and iid_raw is not None and cash_u > 0.0:
            etf_totals[(int(iid_raw), ex_d)] = cash_u
    return [
        ImplementedDividendRecord(
            instrument_id=iid,
            asset_class="etf",
            ex_date=ex_d,
            cash_div_per_share_pretax=cash_u,
            bonus_share_ratio=0.0,
            transfer_share_ratio=0.0,
        )
        for (iid, ex_d), cash_u in sorted(etf_totals.items())
    ]


def load_implemented_statutory_dividends(
    lake_query: _ActiveEventsQueryPort,
    *,
    clock: QueryClock,
    reference_store: ReferenceReaderPort | None = None,
    instrument_ids: Sequence[int] | None = None,
    ex_date_eq: date | None = None,
) -> tuple[ImplementedDividendRecord, ...]:
    """
    Load PIT-visible implemented stock and ETF dividends from the data lake.

    Strictly enforces ``~is_cancelled`` and ``stage == '实施'`` (plus ruling-table
    resolution via :func:`resolve_implemented_dividends` for stocks).
    """
    effective_ref = (
        reference_store
        if reference_store is not None
        else getattr(lake_query, "reference_store", None)
    )
    iids = list(instrument_ids) if instrument_ids is not None else None
    corp_raw = _load_active_events_safe(
        lake_query, "corp_dividend_events", clock=clock, instrument_ids=iids
    )
    etf_raw = _load_active_events_safe(
        lake_query, "etf_dividend_events", clock=clock, instrument_ids=iids
    )
    records = _extract_stock_dividend_records(
        corp_raw,
        clock=clock,
        reference_store=effective_ref,
        instrument_ids=iids,
        ex_date_eq=ex_date_eq,
    )
    records.extend(_extract_etf_dividend_records(etf_raw, ex_date_eq=ex_date_eq))
    records.sort(key=lambda r: (r.ex_date, r.instrument_id, r.asset_class))
    return tuple(records)
