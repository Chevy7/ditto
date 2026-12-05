"""Validate retained ETF share disclosures for one trade date."""

from __future__ import annotations

import base64
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from typing import cast
from urllib.parse import SplitResult, parse_qs, urlsplit
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

import orjson

EXCHANGE_FUND_SHARE_SOURCE = "sse_szse"
RAW_OBSERVATION_BATCHES = """SELECT json_group_array(observation_id) AS observations
    FROM provider_snapshot_raw_observations
    WHERE snapshot_id = ?
    GROUP BY observed_at ORDER BY observed_at DESC"""
type ReadObservation = Callable[[str], tuple[dict[str, object], dict[str, object]]]
_SSE_ORDINARY = "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L"
_SSE_CASH = "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_JYXJJ_SEARCH_L"
_SZSE_REPORT = "scsj_fund_jjgm"
_MAX_PAGE_BYTES = 4 * 2**20
_SHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_CHINA = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True, slots=True)
class _FinalShareReport:
    ticker: str
    units: Decimal
    source: str
    host: str
    path: str
    digest: str
    published: date
    download_path: str | None = None
    api: str = "etf_liquidation_notice"
    fields: str = "liquidation_report"


# local-130: exact issuer originals checked against the listing and share periods.
_FINAL_SHARE_REPORTS = {
    "2018-02-13": _FinalShareReport(
        "159927.SZ",
        Decimal("819.2168"),
        "cninfo",
        "static.cninfo.com.cn",
        "/finalpage/2019-03-28/1205962388.PDF",
        "21650e342eb65acaf25a684843063889d57ff7d40de6e5dc3b316a37458c8f2a",
        date(2019, 3, 28),
        api="etf_final_share_notice",
        fields="pre_conversion_report",
    ),
    "2018-11-05": _FinalShareReport(
        "159942.SZ",
        Decimal("1549.3705"),
        "cninfo",
        "static.cninfo.com.cn",
        "/finalpage/2018-12-24/1205685239.PDF",
        "add0b6f8f7083770d9c953bcf836b2bff0b819fe22e76028f3b965fe832c2b94",
        date(2018, 12, 24),
    ),
    "2023-11-24": _FinalShareReport(
        "159853.SZ",
        Decimal("925.1992"),
        "nffund",
        "www.nffund.com",
        "/nfwebApi/DownLoader.java",
        "5fb0a8044993fd3bcc8cb65682047fda20ab622d16593d28c49bca7e2f917c30",
        date(2024, 1, 8),
        download_path="/main/files/2024/01/05/481067268821.pdf",
    ),
}


def read_exchange_fund_shares(
    read: ReadObservation, observation_ids: tuple[str, ...], day: str
) -> tuple[dict[str, Decimal], date]:
    """Read same-date exchange reports and the verified last-day issuer supplement."""
    try:
        return _read_exchange_fund_shares(read, observation_ids, day)
    except (
        OSError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        ArithmeticError,
        ElementTree.ParseError,
        BadZipFile,
    ) as exc:
        raise ValueError(f"Unreadable exchange share disclosure: {exc}") from exc


def read_exchange_share_batch(
    read: ReadObservation, batches: tuple[tuple[str, ...], ...], day: str
) -> dict[str, Decimal]:
    """Require one complete observation batch without mixing repeat acquisitions."""
    for batch in batches:
        try:
            shares, _ = read_exchange_fund_shares(read, batch, day)
            return shares
        except ValueError:
            continue
    raise ValueError(f"No complete exchange share disclosure batch for {day}")


def verify_exchange_share_recovery(
    connection: sqlite3.Connection, read: ReadObservation
) -> None:
    """Verify complete raw proof for every completed official share snapshot."""
    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    if "provider_snapshots" not in tables:
        return
    receipts = connection.execute(
        "SELECT snapshot_id FROM provider_snapshots WHERE snapshot_id GLOB ?",
        (f"snapshot:{EXCHANGE_FUND_SHARE_SOURCE}:fund_share:sha256:*",),
    )
    for (identity,) in receipts:
        complete = connection.execute(
            """SELECT 1 FROM ingestion_partition_checkpoints
               WHERE status='COMPLETE' AND complete_evidence_id=? LIMIT 1""",
            (identity,),
        ).fetchone()
        if complete is None:
            continue
        scope = connection.execute(
            """SELECT request_start FROM provider_snapshots
               WHERE snapshot_id=? AND dataset_id='fund_share' AND source=?""",
            (identity, EXCHANGE_FUND_SHARE_SOURCE),
        ).fetchone()
        if scope is None:
            raise ValueError(f"Invalid exchange share recovery scope for {identity}")
        (day,) = scope
        batches = tuple(
            tuple(orjson.loads(row[0]))
            for row in connection.execute(RAW_OBSERVATION_BATCHES, (identity,))
        )
        read_exchange_share_batch(read, batches, day)


def _read_exchange_fund_shares(
    read: ReadObservation, observation_ids: tuple[str, ...], day: str
) -> tuple[dict[str, Decimal], date]:
    shares: dict[str, Decimal] = {}
    sse_pages: dict[str, list[tuple[int, int, int, int]]] = {
        _SSE_ORDINARY: [],
        _SSE_CASH: [],
    }
    szse_reports: dict[str, bytes] = {}
    acquired_on = date.fromisoformat(day)
    final_report = _FINAL_SHARE_REPORTS.get(day)
    for observation_id in observation_ids:
        source, url, form, body, observed_on = _read_observation(
            read, observation_id, day
        )
        acquired_on = max(acquired_on, observed_on)
        if (
            source == "sse"
            and url.hostname == "query.sse.com.cn"
            and url.path == "/commonQuery.do"
            and form == "json"
        ):
            sql_id, metadata, rows = _read_sse_page(body, parse_qs(url.query), day)
            sse_pages[sql_id].append((*metadata, len(rows)))
            _add_shares(shares, day, rows)
        elif source == "szse" and url.hostname == "www.szse.cn":
            _register_szse_report(szse_reports, url, form, body, day)
        elif form == "issuer_final_share" and final_report is not None:
            _add_shares(shares, day, [(day, final_report.ticker, final_report.units)])
        else:
            raise ValueError("ETF share observation has an unsupported publisher")
    for pages in sse_pages.values():
        _validate_sse_pagination(pages)
    if szse_reports.keys() != {"xlsx", "json"}:
        raise ValueError("Incomplete SZSE ETF share report")
    rows = _read_szse_export(szse_reports["xlsx"])
    count = int(orjson.loads(szse_reports["json"])[0]["metadata"]["recordcount"])
    if not rows or len(rows) != count:
        raise ValueError("SZSE ETF share export disagrees with its catalogue")
    _add_shares(shares, day, rows)
    if (
        final_report is not None
        and shares.get(final_report.ticker) != final_report.units
    ):
        raise ValueError("Missing or inconsistent last-day ETF share disclosure")
    return shares, acquired_on + timedelta(days=1)


def _read_observation(
    read: ReadObservation, observation_id: str, day: str
) -> tuple[str, SplitResult, str, bytes, date]:
    record, payload = read(observation_id)
    request = cast("dict[str, object]", record["request_parameters"])
    if request["trade_date"] != day:
        raise ValueError("ETF share observation is outside the requested day")
    acquired = datetime.fromisoformat(cast("str", payload["source_acquired_at"]))
    retained = datetime.fromisoformat(cast("str", record["acquired_at"]))
    if acquired.utcoffset() is None or acquired > retained:
        raise ValueError("Invalid exchange share acquisition time")
    encoded = cast("str", payload["content"])
    if payload["encoding"] != "base64" or len(encoded) > 2 * _MAX_PAGE_BYTES:
        raise ValueError("Invalid exchange share observation content")
    body = base64.b64decode(encoded, validate=True)
    digest = sha256(body).hexdigest()
    if not 0 < len(body) <= _MAX_PAGE_BYTES or digest != payload["source_sha256"]:
        raise ValueError("Invalid exchange share observation digest")
    url = urlsplit(cast("str", request["url"]))
    if url.scheme != "https":
        raise ValueError("Invalid exchange share observation URL")
    source = cast("str", record["source"])
    form = cast("str", payload["format"])
    observed_on = acquired.astimezone(_CHINA).date()
    if form == "pdf":
        report = _FINAL_SHARE_REPORTS.get(day)
        if (
            report is None
            or source != report.source
            or request.get("source_ticker") != report.ticker
            or record["api_name"] != report.api
            or record.get("request_fields") != report.fields
            or url.hostname != report.host
            or url.path != report.path
            or parse_qs(url.query).get("filePath", [])
            != ([report.download_path] if report.download_path else [])
            or digest != report.digest
            or payload.get("source_publication_date") != report.published.isoformat()
            or observed_on < report.published
        ):
            raise ValueError("Unverified ETF final-day share report")
        form = "issuer_final_share"
    elif record["api_name"] != "published_etf_share_census" or form not in {
        "json",
        "xlsx",
    }:
        raise ValueError("ETF share observation has an unsupported report type")
    return source, url, form, body, observed_on


def _register_szse_report(
    reports: dict[str, bytes], url: SplitResult, form: str, body: bytes, day: str
) -> None:
    params = parse_qs(url.query)
    if (
        params.get("txtStart") != [day]
        or params.get("txtEnd") != [day]
        or params.get("CATALOGID") != [_SZSE_REPORT]
        or params.get("jjlb") != ["ETF"]
        or params.get("TABKEY") != ["tab1"]
        or "txtDm" in params
    ):
        raise ValueError("SZSE share report is outside the daily ETF market scope")
    routes = {
        "xlsx": (["xlsx"], "/api/report/ShowReport"),
        "json": (["JSON"], "/api/report/ShowReport/data"),
    }
    if form in reports or routes.get(form) != (params.get("SHOWTYPE"), url.path):
        raise ValueError("Repeated or invalid SZSE ETF share report")
    reports[form] = body


def _read_sse_page(
    body: bytes, params: dict[str, list[str]], day: str
) -> tuple[str, tuple[int, int, int], list[tuple[str, str, Decimal]]]:
    (sql_id,) = params["sqlId"]
    (requested_page,) = params["pageHelp.pageNo"]
    if (
        params.get("STAT_DATE") != [day]
        or sql_id not in {_SSE_ORDINARY, _SSE_CASH}
        or params.get("isPagination") != ["true"]
    ):
        raise ValueError("SSE share page is outside the daily ETF market scope")
    report = orjson.loads(body)
    meta = report["pageHelp"]
    page, count, total = (int(meta[key]) for key in ("pageNo", "pageCount", "total"))
    if page != int(requested_page):
        raise ValueError("SSE share page number disagrees with the request")
    result = cast("list[dict[str, str]] | None", report["result"])
    rows = [
        (
            str(row["STAT_DATE"]),
            str(row["SEC_CODE"]) + ".SH",
            Decimal(row["TOT_VOL"].replace(",", "")),
        )
        for row in result or []
    ]
    return sql_id, (page, count, total), rows


def _validate_sse_pagination(pages: list[tuple[int, int, int, int]]) -> None:
    if not pages:
        raise ValueError("Missing SSE ETF share disclosure")
    _, page_count, total, _ = pages[0]
    if (
        len(pages) != max(1, page_count)
        or sorted((page, count, rows) for page, count, rows, _ in pages)
        != [(page, page_count, total) for page in range(1, max(1, page_count) + 1)]
        or sum(rows for _, _, _, rows in pages) != total
    ):
        raise ValueError("Incomplete SSE ETF share disclosure")


def _read_szse_export(body: bytes) -> list[tuple[str, str, Decimal]]:
    with ZipFile(BytesIO(body)) as workbook:
        sheet = workbook.getinfo("xl/worksheets/sheet1.xml")
        if sheet.file_size >= _MAX_PAGE_BYTES:
            raise ValueError("SZSE ETF share worksheet exceeds the supported size")
        document = workbook.read(sheet).decode("utf-8-sig")
        if "<!DOCTYPE" in document or "<!ENTITY" in document:
            raise ValueError(
                "SZSE ETF share worksheet contains a document type or entity"
            )
        xml = ElementTree.fromstring(document)  # noqa: S314 - bounded UTF-8 with DTD and entities rejected above
    rows = [
        [cell.text or "" for cell in row.iter(f"{_SHEET_NS}t")]
        for row in xml.iter(f"{_SHEET_NS}row")
    ]
    if not rows or rows[0] != ["日期", "基金代码", "基金简称", "基金规模(份)"]:
        raise ValueError("Unrecognized SZSE ETF share worksheet")
    return [
        (when, f"{code.rstrip(' ')}.SZ", Decimal(amount.replace(",", "")) / 10_000)
        for when, code, _, amount in rows[1:]
    ]


def _add_shares(
    shares: dict[str, Decimal], day: str, rows: list[tuple[str, str, Decimal]]
) -> None:
    for when, ticker, count in rows:
        if (
            when != day
            or re.fullmatch(r"[0-9]{6}\.(SH|SZ)", ticker) is None
            or ticker in shares
            or not count.is_finite()
            or count < 0
        ):
            raise ValueError("Invalid, repeated or out-of-date ETF share value")
        shares[ticker] = count
