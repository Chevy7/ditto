"""A 2014-2026 decade ETF pool drives the full page journey over the real engine.

Twelve declared broad-index-category ETFs with staggered listing dates enter by
lifecycle: six pre-2014 members, one mid-window listing (159941.SZ 2014-12-15),
three later listings (512880/159985/588000) and one terminated member
(159917.SZ, frozen exit fact 2015-08-27 with its real final close 1.770).
One cash dividend (159901.SZ), one 1:4 share conversion with a carried
zero-volume session (159941.SZ 2022-07-05/06, real facts of #762), one
declared-band limit day (510880.SH) and the dated 159915 band change
(10% -> 20% on 2020-08-24) exercise the event lanes. The calendar spans the
full 2012-2027 decade with a sparse open-session grid (four anchors per month
plus every event session) so the journey covers thirteen calendar years of
lifecycle without paying a full ~2700-session engine cost; volumes and prices
are synthetic.
"""

import os
from datetime import date, timedelta
from pathlib import Path

import polars as pl
from ditto_application.commands.strategy import (
    CreateStrategyCommand,
    CreateStrategyHandler,
    PublishStrategyCommand,
    PublishStrategyHandler,
)
from ditto_apps.registry.container import make_app_container
from ditto_data.models.metadata import InstrumentRegistration
from ditto_data.sources.etf_share_conversions import EtfShareConversionsConfigSource
from ditto_data.storage.metadata.instrument.instrument_writer import InstrumentWriter
from ditto_data.storage.metadata.universe.universe_writer import UniverseWriter
from ditto_platform.foundation import DataCache, SQLiteClient, SQLitePool
from ditto_strategy.governance.service import GovernanceService
from ditto_strategy.storage.sqlite.services.strategy_catalog_service import (
    StrategyCatalogService,
)

from tests.system.fixtures.historical_backtest_app import app, retain_history_payload

_UNIVERSE = "etf_decade_fixture"
_RUN_START = date(2014, 1, 1)
_RUN_END = date(2026, 11, 6)
# 净值/因子载荷覆盖到运行末日；日历额外覆盖前后边界（含 end+31 天回看）。
_DATA_END = _RUN_END
_CALENDAR = (date(2012, 1, 1), date(2027, 6, 30))
# 事件事实（真实公开事实锚定，见 docs/evidence 各票证据）。
_DIV_CASH = 0.1
_DIV_RECORD = date(2015, 6, 8)
_DIV_EX = date(2015, 6, 9)
_DIV_PAY = date(2015, 6, 15)
_SPLIT = date(2022, 7, 5)
_HALTED = date(2022, 7, 6)
_LIMIT_DAY = date(2016, 7, 5)
# (iid, ticker, exchange, list_date, delist_date, base_price)
_ETFS = (
    (2_009_181, "510180.SH", "SSE", "2006-04-13", None, 6.0),
    (2_009_901, "159901.SZ", "SZSE", "2006-04-24", None, 1.2),
    (2_009_881, "510880.SH", "SSE", "2007-01-18", None, 2.6),
    (2_009_915, "159915.SZ", "SZSE", "2011-12-09", None, 1.8),
    (2_009_101, "511010.SH", "SSE", "2013-03-25", None, 100.0),
    (2_009_900, "510900.SH", "SSE", "2012-10-22", None, 1.5),
    (2_009_917, "159917.SZ", "SZSE", "2012-04-06", "2015-08-27", 1.7),
    (2_009_941, "159941.SZ", "SZSE", "2014-12-15", None, 2.384),
    (2_012_880, "512880.SH", "SSE", "2016-07-08", None, 1.0),
    (2_009_985, "159985.SZ", "SZSE", "2019-12-05", None, 0.8),
    (2_008_800, "588000.SH", "SSE", "2020-11-16", None, 1.4),
    (2_012_100, "512100.SZ", "SZSE", "2016-11-03", None, 1.1),
)
# 159917 退市前三个真实收盘锚（#764 固定事实）。
_159917_FINAL = {
    date(2015, 8, 24): 1.746,
    date(2015, 8, 25): 1.615,
    date(2015, 8, 26): 1.77,
}


# 每月四个锚点日（1/9/17/25 起的第一个工作日）构成稀疏开市格。
_MONTH_ANCHORS = (1, 9, 17, 25)
# 事件会话强制开市：登记/除息/派息、退市锚定与退出、限幅日、折算与停牌。
_PINNED = frozenset(
    {
        _DIV_RECORD,
        _DIV_EX,
        _DIV_PAY,
        date(2015, 8, 24),
        date(2015, 8, 25),
        date(2015, 8, 26),
        _LIMIT_DAY,
        date(2022, 7, 1),
        date(2022, 7, 4),
        _SPLIT,
        _HALTED,
        date(2022, 7, 7),
        date(2020, 11, 16),
        date(2020, 11, 17),
    }
)


def _first_weekday_on_or_after(day: date) -> date:
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def _open_days(start: date, end: date) -> list[date]:
    """每月锚点 + 事件会话，落在 [start, end] 内的升序开市日。"""
    days: set[date] = set()
    cursor = date(start.year, start.month, 1)
    while cursor <= end:
        for anchor in _MONTH_ANCHORS:
            day = _first_weekday_on_or_after(date(cursor.year, cursor.month, anchor))
            if start <= day <= end:
                days.add(day)
        cursor = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)
    return sorted(days | {day for day in _PINNED if start <= day <= end})


def _drift(index: int, day: date) -> float:
    """确定性年度交替漂移：让年度表、轮动换手与回撤都有真实读数."""
    phase = (day.year + index) % 4
    yearly = {0: 0.18, 1: -0.12, 2: 0.06, 3: -0.04}[phase]
    sessions = 260.0
    daily = (1.0 + yearly) ** (1.0 / sessions) - 1.0
    # 轻微日内锯齿，避免完全平滑的曲线。
    wobble = 0.0008 if day.day % 3 == 0 else -0.0004 if day.day % 3 == 1 else 0.0
    return daily + wobble


def _prices(
    index: int, ticker: str, base: float, days: list[date]
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    previous = base
    for day in days:
        if ticker == "159917.SZ":
            price = (
                _159917_FINAL[day]
                if day in _159917_FINAL
                else round(previous * (1.008 if day >= date(2015, 4, 1) else 1.0005), 3)
            )
        elif ticker == "159941.SZ":
            if day >= _SPLIT:
                # 1:4 折算：参考价 ×0.25，首日 pre_close 恰为折算基准 0.596。
                price = 0.596 if day == _SPLIT else round(previous * 1.0005, 3)
            else:
                price = round(previous * (1 + _drift(index, day)), 3)
        else:
            price = round(previous * (1 + _drift(index, day)), 3)
        if ticker == "159901.SZ" and day == _DIV_EX:
            # 现金分红除息日：除息参考价 = 前收盘 − 每份现金（按 tick 取整）。
            price = round(previous - _DIV_CASH, 3)
        if ticker == "510880.SH" and day == _LIMIT_DAY:
            # 声明 10% 限幅内一字到带：收盘恰为前收盘 ×1.1。
            price = round(previous * 1.1, 3)
        pre_close = previous
        # 除息/折算日的 pre_close 是交易所发布的除权参考价，不是前收盘原值。
        if ticker == "159941.SZ" and day == _SPLIT:
            pre_close = round(previous / 4, 3)
        if ticker == "159901.SZ" and day == _DIV_EX:
            pre_close = price
        halted = ticker == "159941.SZ" and day == _HALTED
        rows.append(
            {
                "source_ticker": ticker,
                "trade_date": day,
                "knowledge_date": day + timedelta(days=1),
                "open": pre_close,
                "high": max(pre_close, price),
                "low": min(pre_close, price),
                "close": price,
                "pre_close": pre_close,
                "volume": 0.0 if halted else 2_000_000.0,
                "amount": 0.0 if halted else round(price * 2_000_000.0, 2),
            }
        )
        if not halted:
            previous = price
    return rows


def _bars() -> tuple[pl.DataFrame, pl.DataFrame]:
    """全池 ETF 行情与沪深300 基准（同一合成日历）."""
    etf_rows: list[dict[str, object]] = []
    for index, (_, ticker, _, listed, delisted, base) in enumerate(_ETFS):
        first = max(date.fromisoformat(listed), date(2012, 1, 1))
        last = (
            date.fromisoformat(delisted) - timedelta(days=1) if delisted else _DATA_END
        )
        etf_rows += _prices(index, ticker, base, _open_days(first, last))
    benchmark = _prices(0, "000300.SH", 3300.0, _open_days(date(2013, 1, 1), _DATA_END))
    return pl.DataFrame(etf_rows), pl.DataFrame(benchmark)


def _fund_adj(etfs: pl.DataFrame) -> pl.DataFrame:
    """折算成员自折算日因子 ×4；分红成员自除息日起持有恒定因子（不逐日复利）。"""
    dividend = etfs.filter(
        (pl.col("source_ticker") == "159901.SZ") & (pl.col("trade_date") == _DIV_EX)
    )
    pre_ex = etfs.filter(
        (pl.col("source_ticker") == "159901.SZ") & (pl.col("trade_date") < _DIV_EX)
    )["close"][-1]
    ex_reference = float(dividend["pre_close"][0])
    ex_ratio = round(float(pre_ex) / ex_reference, 4)
    return etfs.select("source_ticker", "trade_date", "knowledge_date").with_columns(
        pl.when(pl.col("source_ticker") == "159941.SZ")
        .then(pl.when(pl.col("trade_date") >= _SPLIT).then(4.0).otherwise(1.0))
        .when(
            (pl.col("source_ticker") == "159901.SZ") & (pl.col("trade_date") >= _DIV_EX)
        )
        .then(ex_ratio)
        .otherwise(1.0)
        .alias("adj_factor")
    )


def _etf_dividend() -> pl.DataFrame:
    """159901 一笔完整现金分红（公告先于登记日，事实与公告分离）。"""
    return pl.DataFrame(
        [
            {
                "source_ticker": "159901.SZ",
                "knowledge_date": date(2015, 6, 1),
                "implementation_date": date(2015, 6, 1),
                "div_proc": "实施",
                "record_date": _DIV_RECORD,
                "ex_dividend_date": _DIV_EX,
                "pay_date": _DIV_PAY,
                "gross_dividend_per_share": _DIV_CASH,
                "stock_dividend_ratio": 0.0,
            }
        ]
    )


_RULE_FIELDS = (
    ("trading_category", "equity", "text"),
    ("trading_currency", "CNY", "text"),
    ("lot_size", "100", "count"),
    ("tick_size", "0.001", "price"),
    ("settlement_cycle", "1", "days"),
)


def _reference() -> pl.DataFrame:
    """逐标的分段声明；159915 在 2020-08-24 由 10% 改 20%（#758 事实）。"""
    rows = []
    for _, ticker, _, listed, _, _ in _ETFS:
        start = max(date.fromisoformat(listed), _RUN_START).isoformat()
        for field, value, unit in _RULE_FIELDS:
            rows.append(
                {
                    "source_ticker": ticker,
                    "field": field,
                    "value": value,
                    "unit": unit,
                    "effective_from": start,
                    "effective_to": None,
                    "basis": "synthetic dated exchange declaration (decade fixture)",
                }
            )
        limit = "0.2" if ticker == "588000.SH" else "0.1"
        rows.append(
            {
                "source_ticker": ticker,
                "field": "price_limit_pct",
                "value": limit,
                "unit": "ratio",
                "effective_from": start,
                "effective_to": "2020-08-23" if ticker == "159915.SZ" else None,
                "basis": "synthetic dated exchange declaration (decade fixture)",
            }
        )
        if ticker == "159915.SZ":
            rows.append(
                {
                    "source_ticker": ticker,
                    "field": "price_limit_pct",
                    "value": "0.2",
                    "unit": "ratio",
                    "effective_from": "2020-08-24",
                    "effective_to": None,
                    "basis": "szse 2020-08-24 first 20% band list (decade fixture)",
                }
            )
    return pl.DataFrame(
        rows,
        schema={
            "source_ticker": pl.String,
            "field": pl.String,
            "value": pl.String,
            "unit": pl.String,
            "effective_from": pl.String,
            "effective_to": pl.String,
            "basis": pl.String,
        },
    )


def _seed() -> None:
    pool = SQLitePool(
        str(Path(os.environ["DITTO_STATE_ROOT"]) / "metadata/metadata.sqlite")
    )
    client = SQLiteClient(pool)
    try:
        for iid, ticker, exchange, listed, delisted, _ in _ETFS:
            InstrumentWriter(client=client, cache=None).register(
                iid,
                InstrumentRegistration(
                    source_ticker=ticker,
                    ticker=ticker[:6],
                    name="ETF十年窗固定样例",
                    exchange=exchange,
                    asset_class="etf",
                    list_date=listed,
                    delist_date=delisted,
                ),
            )
        universe = UniverseWriter(client, DataCache())
        universe.create_universe(_UNIVERSE, "ETF十年窗固定样例")
        # 成员自运行首日起在池（晚上市者由生命周期参与门控），不静默缩池。
        universe.add_constituents(
            _UNIVERSE,
            [
                {
                    "instrument_id": iid,
                    "effective_from": "2014-01-01",
                    "source": "synthetic",
                }
                for iid, *_ in _ETFS
            ],
        )
    finally:
        pool.close_all()
    # 日历覆盖每个自然日（含周末），is_open 标记稀疏开市格成员；
    # get_schedule 要求区间内每个自然日都有行，缺行即 incomplete frozen calendar。
    calendar_days = pl.date_range(_CALENDAR[0], _CALENDAR[1], eager=True)
    open_set = pl.Series("_open", _open_days(_CALENDAR[0], _CALENDAR[1])).cast(pl.Date)
    retain_history_payload(
        "calendar",
        pl.DataFrame({"trade_date": calendar_days}).with_columns(
            pl.col("trade_date").is_in(open_set).alias("is_open")
        ),
        period=(_CALENDAR[0].isoformat(), _CALENDAR[1].isoformat()),
    )
    etfs, benchmark = _bars()
    retain_history_payload(
        "etf_daily",
        etfs,
        period=("2006-01-01", _DATA_END.isoformat()),
    )
    retain_history_payload(
        "index_daily",
        benchmark,
        period=("2013-01-01", _DATA_END.isoformat()),
    )
    retain_history_payload(
        "etf_dividend",
        _etf_dividend(),
        period=("2006-01-01", _DATA_END.isoformat()),
    )
    retain_history_payload(
        "etf_share_conversions",
        # 真实声明文件随票 766/768 批次扩充了宽基池折算（159901/510500 等）；
        # 本固定样例的合成行情只建模 159941 的 1:4 折算，故按车道过滤到
        # 已建模事件，未建模声明的因子核对会 fail-closed 拒绝整条旅程。
        EtfShareConversionsConfigSource(
            Path(__file__).resolve().parents[3]
            / "config/default/etf_share_conversions.json"
        )
        .fetch_etf_share_conversions()
        .filter(pl.col("source_ticker") == "159941.SZ"),
        period=("2006-01-01", _DATA_END.isoformat()),
        source="config",
    )
    retain_history_payload(
        "etf_reference",
        _reference(),
        period=("2006-01-01", _DATA_END.isoformat()),
        source="config",
    )
    container = make_app_container()
    try:
        catalog = container.get(StrategyCatalogService)
        governance = container.get(GovernanceService)
        for strategy_id, seed_id, name in (
            (
                "etf_decade_rotation_fixture",
                "seed_etf_industry_rotation",
                "ETF轮动十年窗固定样例",
            ),
            (
                "etf_decade_trend_fixture",
                "seed_etf_trend_swing",
                "ETF趋势十年窗固定样例",
            ),
        ):
            record = catalog.get_spec(seed_id, 1)
            assert record is not None
            spec = {
                **record.spec_json,
                "strategy_id": strategy_id,
                "name": name,
                "universe": _UNIVERSE,
            }
            CreateStrategyHandler(governance).handle(
                CreateStrategyCommand(
                    strategy_id=strategy_id, name=name, spec_json=spec
                )
            )
            PublishStrategyHandler(governance).handle(
                PublishStrategyCommand(strategy_id=strategy_id, version=1)
            )
    finally:
        container.close()


_seed()


@app.post("/system-fixture/decade/repair")
def repair_decade() -> dict[str, bool]:
    """补齐运行首请求缺失的 fund_adj 证据（唯一注入点）。"""
    etfs, _ = _bars()
    retain_history_payload(
        "fund_adj",
        _fund_adj(etfs),
        period=("2006-01-01", _DATA_END.isoformat()),
    )
    return {"repaired": True}
