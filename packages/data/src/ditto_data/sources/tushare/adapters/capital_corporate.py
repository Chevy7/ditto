"""Tushare corporate actions from repurchase and restricted-share release."""

from __future__ import annotations

import polars as pl
from ditto_platform.foundation import Metrics, logger, traced

from ditto_data.sources.tushare.adapters.base import BaseTushareAdapter
from ditto_data.sources.tushare.client import retain_tushare_row_identity
from ditto_data.sources.tushare.processors.error_handler import (
    tushare_fetch_error_handler,
)
from ditto_data.sources.tushare.processors.mappings import SHARE_BUYBACK_MAPPING
from ditto_data.sources.tushare.processors.transformer import TushareDataTransformer

_CORPORATE_ACTION_COLUMNS = (
    "source_ticker",
    "action_type",
    "action_date",
    "knowledge_date",
    "effective_from",
    "effective_to",
    "description",
    "source_observation_id",
    "source_available_on",
    "observation_ordinal",
)


def _empty_corporate_actions() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "source_ticker": pl.String,
            "action_type": pl.String,
            "action_date": pl.Date,
            "knowledge_date": pl.Date,
            "effective_from": pl.Date,
            "effective_to": pl.Date,
            "description": pl.String,
            "source_observation_id": pl.String,
            "source_available_on": pl.Date,
            "observation_ordinal": pl.UInt32,
        }
    )


def _date(name: str) -> pl.Expr:
    return pl.col(name).cast(pl.String).str.to_date("%Y%m%d", strict=False)


def _source_row_identity(value: pl.DataFrame) -> tuple[pl.Expr, ...]:
    return tuple(
        pl.col(name) if name in value.columns else pl.lit(None, dtype=dtype).alias(name)
        for name, dtype in (
            ("source_observation_id", pl.String),
            ("source_available_on", pl.Date),
            ("observation_ordinal", pl.UInt32),
        )
    )


def _normalized_repurchase(value: pl.DataFrame) -> pl.DataFrame:
    if value.is_empty():
        return _empty_corporate_actions()
    knowledge_date = pl.coalesce(
        _date("ann_date"),
        _date("end_date"),
        _date("exp_date"),
    )
    action_date = pl.coalesce(
        _date("end_date"),
        _date("ann_date"),
        _date("exp_date"),
    )
    return value.select(
        pl.col("ts_code").cast(pl.String).alias("source_ticker"),
        pl.lit("share_repurchase").alias("action_type"),
        action_date.alias("action_date"),
        knowledge_date.alias("knowledge_date"),
        knowledge_date.alias("effective_from"),
        pl.lit(None, dtype=pl.Date).alias("effective_to"),
        pl.concat_str(
            pl.lit("progress="),
            pl.col("proc").cast(pl.String).fill_null("unknown"),
            pl.lit(";volume="),
            pl.col("vol").cast(pl.String).fill_null("unknown"),
            pl.lit(";amount="),
            pl.col("amount").cast(pl.String).fill_null("unknown"),
        ).alias("description"),
        *_source_row_identity(value),
    )


def _normalized_share_float(value: pl.DataFrame) -> pl.DataFrame:
    if value.is_empty():
        return _empty_corporate_actions()
    knowledge_date = pl.coalesce(_date("ann_date"), _date("float_date"))
    action_date = pl.coalesce(_date("float_date"), _date("ann_date"))
    return value.select(
        pl.col("ts_code").cast(pl.String).alias("source_ticker"),
        pl.lit("restricted_share_release").alias("action_type"),
        action_date.alias("action_date"),
        knowledge_date.alias("knowledge_date"),
        knowledge_date.alias("effective_from"),
        pl.lit(None, dtype=pl.Date).alias("effective_to"),
        pl.concat_str(
            pl.lit("share_type="),
            pl.col("share_type").cast(pl.String).fill_null("unknown"),
            pl.lit(";holder="),
            pl.col("holder_name").cast(pl.String).fill_null("unknown"),
            pl.lit(";shares="),
            pl.col("float_share").cast(pl.String).fill_null("unknown"),
            pl.lit(";ratio="),
            pl.col("float_ratio").cast(pl.String).fill_null("unknown"),
        ).alias("description"),
        *_source_row_identity(value),
    )


def _normalized_corporate_actions(
    repurchase: pl.DataFrame,
    share_float: pl.DataFrame,
) -> pl.DataFrame:
    normalized = pl.concat(
        (_normalized_repurchase(repurchase), _normalized_share_float(share_float))
    )
    if normalized.is_empty():
        return _empty_corporate_actions()
    return normalized.sort(
        "action_date",
        "source_ticker",
        "action_type",
        "knowledge_date",
        "effective_from",
        "effective_to",
        "description",
        "source_observation_id",
        "observation_ordinal",
    ).select(_CORPORATE_ACTION_COLUMNS)


__all__ = [
    "REPURCHASE_LAKE_SCHEMA",
    "SHARE_FLOAT_LAKE_SCHEMA",
    "CapitalCorporateTushareAdapter",
    "normalize_repurchase_frame",
    "normalize_share_float_frame",
]

SHARE_FLOAT_LAKE_SCHEMA: dict[str, type[pl.DataType]] = {
    "ts_code": pl.String,
    "ann_date": pl.Date,
    "float_date": pl.Date,
    "float_share": pl.Float64,
    "float_ratio": pl.Float64,
    "holder_name": pl.String,
    "share_type": pl.String,
}

REPURCHASE_LAKE_SCHEMA: dict[str, type[pl.DataType]] = {
    "ts_code": pl.String,
    "ann_date": pl.Date,
    "end_date": pl.Date,
    "exp_date": pl.Date,
    "proc": pl.String,
    "vol": pl.Float64,
    "amount": pl.Float64,
}


def normalize_share_float_frame(raw: pl.DataFrame) -> pl.DataFrame:
    """
    Normalize Tushare ``share_float`` to structured numeric Lake v2 columns.

    Tushare ``share_float`` returns ``float_share`` in shares and ``float_ratio``
    in percent (converted to decimal ``/ 100.0``).
    """
    if raw.is_empty():
        return pl.DataFrame(schema=SHARE_FLOAT_LAKE_SCHEMA)
    return (
        raw.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            pl.coalesce(_date("ann_date"), _date("float_date")).alias("ann_date"),
            _date("float_date").alias("float_date"),
            pl.col("float_share").cast(pl.Float64, strict=False).alias("float_share"),
            (pl.col("float_ratio").cast(pl.Float64, strict=False) / 100.0).alias(
                "float_ratio"
            ),
            pl.col("holder_name").cast(pl.String).fill_null("").alias("holder_name"),
            pl.col("share_type").cast(pl.String).fill_null("").alias("share_type"),
        )
        .filter(pl.col("ann_date").is_not_null() & pl.col("float_date").is_not_null())
        .sort(["ann_date", "ts_code", "float_date", "holder_name"])
    )


def normalize_repurchase_frame(raw: pl.DataFrame) -> pl.DataFrame:
    """
    Normalize Tushare ``repurchase`` to structured numeric Lake v2 columns.

    Tushare ``repurchase`` returns ``vol`` in shares and ``amount`` in RMB yuan.
    """
    if raw.is_empty():
        return pl.DataFrame(schema=REPURCHASE_LAKE_SCHEMA)
    return (
        raw.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            pl.coalesce(_date("ann_date"), _date("end_date"), _date("exp_date")).alias(
                "ann_date"
            ),
            _date("end_date").alias("end_date"),
            _date("exp_date").alias("exp_date"),
            pl.col("proc").cast(pl.String).fill_null("unknown").alias("proc"),
            pl.col("vol").cast(pl.Float64, strict=False).alias("vol"),
            pl.col("amount").cast(pl.Float64, strict=False).alias("amount"),
        )
        .filter(pl.col("ann_date").is_not_null())
        .sort(["ann_date", "ts_code", "proc"])
    )


class CapitalCorporateTushareAdapter(BaseTushareAdapter):
    """Read structured Tushare repurchase and restricted-share release tables."""

    @traced("source.tushare.fetch_share_float")
    def fetch_share_float(
        self,
        *,
        ts_code: str | None = None,
        ann_date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """Fetch structured numeric restricted-share release (``share_float``) rows."""
        with tushare_fetch_error_handler("share_float", "share_float"):
            params: dict[str, str] = {
                "api_name": "share_float",
                "fields": (
                    "ts_code,ann_date,float_date,float_share,float_ratio,"
                    "holder_name,share_type"
                ),
            }
            for key, value in (
                ("ts_code", ts_code),
                ("ann_date", ann_date),
                ("start_date", start_date),
                ("end_date", end_date),
            ):
                if value:
                    params[key] = value.replace("-", "")
            raw = self._client.query(**params)
            result = normalize_share_float_frame(raw)
            Metrics.data_records.add(
                result.height,
                {"source": "tushare", "dataset": "share_float", "status": "success"},
            )
            return result

    @traced("source.tushare.fetch_repurchase")
    def fetch_repurchase(
        self,
        *,
        ts_code: str | None = None,
        ann_date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """Fetch structured numeric share repurchase (``repurchase``) rows."""
        with tushare_fetch_error_handler("repurchase", "repurchase"):
            params: dict[str, str] = {
                "api_name": "repurchase",
                "fields": "ts_code,ann_date,end_date,proc,exp_date,vol,amount",
            }
            for key, value in (
                ("ts_code", ts_code),
                ("ann_date", ann_date),
                ("start_date", start_date),
                ("end_date", end_date),
            ):
                if value:
                    params[key] = value.replace("-", "")
            raw = self._client.query(**params)
            result = normalize_repurchase_frame(raw)
            Metrics.data_records.add(
                result.height,
                {"source": "tushare", "dataset": "repurchase", "status": "success"},
            )
            return result

    @traced("source.tushare.fetch_corporate_actions")
    def fetch_corporate_actions(
        self,
        ts_code: str | None = None,
        ann_date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """
        获取公司行为数据.

        Args:
            ts_code: 股票代码 (e.g., "000001.SZ")
            ann_date: 精确公告日期 (YYYYMMDD)
            start_date: 开始日期 (YYYYMMDD)
            end_date: 结束日期 (YYYYMMDD)

        Returns:
            DataFrame with columns:
            - source_ticker: 股票代码
            - action_type: 行为类型
            - action_date: 行为日期
            - knowledge_date: 知识日期
            - effective_from: 生效日期
            - effective_to: 失效日期
            - description: 描述

        Raises:
            SourceFetchError: If fetch fails.

        """
        logger.info(
            "Fetching Tushare corporate actions",
            event="tushare_corporate_actions_fetch_start",
            ts_code=ts_code,
            start_date=start_date,
            end_date=end_date,
        )

        with (
            tushare_fetch_error_handler("corporate_actions", "repurchase+share_float"),
            retain_tushare_row_identity(),
        ):
            common = {
                key: value
                for key, value in {
                    "ts_code": ts_code,
                    "ann_date": ann_date,
                    "start_date": start_date,
                    "end_date": end_date,
                }.items()
                if value
            }
            repurchase = self._client.query(
                api_name="repurchase",
                fields=("ts_code,ann_date,end_date,proc,exp_date,vol,amount"),
                **common,
            )
            share_float = self._client.query(
                api_name="share_float",
                fields=(
                    "ts_code,ann_date,float_date,float_share,float_ratio,"
                    "holder_name,share_type"
                ),
                **common,
            )
            result = _normalized_corporate_actions(repurchase, share_float)

            row_count = len(result)
            logger.info(
                "Tushare corporate actions fetched",
                event="tushare_corporate_actions_fetch_complete",
                row_count=row_count,
            )
            Metrics.data_records.add(
                row_count,
                {
                    "source": "tushare",
                    "dataset": "corporate_actions",
                    "status": "success",
                },
            )

            return result

    @traced("source.tushare.fetch_share_buyback")
    def fetch_share_buyback(
        self,
        ts_code: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """
        获取限售解禁数据.

        holder_name/share_type 是解禁行的身份列（票 local-023）：同一
        float_date 按持有人一行（002933.SZ 2021-08-30 实测同日 5+ 行；
        余江/兰灿红同股数不同持有人，五列投影下会塌缩为完全重复）；
        修订对（同持有人同解禁日、仅 ann_date 分歧，#1130）在 7 列下
        仍互为独立行——本路径无 catalog 写入，折叠语义由消费方裁决.

        Args:
            ts_code: 股票代码 (e.g., "000001.SZ")
            start_date: 开始日期 (YYYYMMDD)
            end_date: 结束日期 (YYYYMMDD)

        Returns:
            DataFrame with columns:
            - source_ticker: 股票代码
            - announcement_date: 公告日期
            - effective_date: 解禁日期
            - float_shares: 解禁股数
            - float_ratio: 解禁比例
            - holder_name: 持有人名称（解禁行身份列，local-023）
            - share_type: 股份类别

        Raises:
            SourceFetchError: If fetch fails.

        """
        logger.info(
            "Fetching Tushare share buyback data",
            event="tushare_share_buyback_fetch_start",
            ts_code=ts_code,
            start_date=start_date,
            end_date=end_date,
        )

        with tushare_fetch_error_handler("share_buyback", "share_float"):
            params: dict[str, str] = {
                "api_name": "share_float",
                # 7 列对齐 corporate_actions 组合路径（local-023）
                "fields": (
                    "ts_code,ann_date,float_date,float_share,float_ratio,"
                    "holder_name,share_type"
                ),
            }

            if ts_code:
                params["ts_code"] = ts_code
            if start_date:
                params["start_date"] = start_date
            if end_date:
                params["end_date"] = end_date

            response = self._client.query(**params)

            result = TushareDataTransformer.transform(
                response, "share_buyback", SHARE_BUYBACK_MAPPING
            )

            row_count = len(result)
            logger.info(
                "Tushare share buyback data fetched",
                event="tushare_share_buyback_fetch_complete",
                row_count=row_count,
            )
            Metrics.data_records.add(
                row_count,
                {
                    "source": "tushare",
                    "dataset": "share_buyback",
                    "status": "success",
                },
            )

            return result
