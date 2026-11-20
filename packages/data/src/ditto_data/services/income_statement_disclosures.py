"""Reviewed issuer income statements, with the originals retained by checksum."""

from datetime import date
from functools import cache

from ditto_data.config.data_source import IssuerNotice


class IssuerIncomeStatement(IssuerNotice):
    """A reviewed consolidated statement with explicitly proven amounts."""

    source_ticker: str
    report_date: date
    values: dict[str, float | None]


@cache
def reviewed_income_statements() -> tuple[IssuerIncomeStatement, ...]:
    """Return the three published states of Haiqin Energy's 2025 interim results."""
    original = {
        "revenue": 325_318_322.41,
        "operating_revenue": 325_318_322.41,
        "operating_profit": 12_130_763.63,
        "net_profit": 7_468_627.52,
        "eps": 0.032,
        "operate_cost": 308_257_341.30,
        "sale_exp": 674_998.03,
        "admin_exp": 6_116_676.94,
        "fin_exp": 977_231.83,
        "rd_exp": None,
        "total_profit": 10_933_950.20,
        "income_tax": 3_465_322.68,
        "diluted_eps": 0.032,
    }
    # The April notice reports these corrections. The last published EPS was
    # still .032 until the issuer provided the full corrected statement in June.
    corrected = {
        **original,
        "operating_profit": 12_184_738.67,
        "net_profit": 7_522_602.56,
        "operate_cost": 308_203_366.26,
        "total_profit": 10_987_925.24,
    }
    return tuple(
        IssuerIncomeStatement.model_validate(
            {
                "source_ticker": "600753.SH",
                "report_date": "2025-06-30",
                "observed_at": "2026-11-20T02:58:44Z",
                "notice_date": day,
                "notice_url": f"https://static.cninfo.com.cn/finalpage/{day}/{notice}.PDF",
                "notice_sha256": digest,
                "values": values,
            }
        )
        for day, notice, digest, values in (
            (
                "2025-08-23",
                "1224558902",
                "f7dbb4d0a66668d27d87df2595b8279fbcf578b5c45a941873675130cc108b2e",
                original,
            ),
            (
                "2026-04-11",
                "1225096722",
                "2594e09c8ee86ef8f32c51a4315f9a71aa5cb88e715d72f32a7920e498c013b6",
                corrected,
            ),
            (
                "2026-06-11",
                "1225362958",
                "87a7cd8850468baf5ac1a7aff0923ad444b5a21a1588273c32ab3d0ff9d218f1",
                {**corrected, "eps": 0.033, "diluted_eps": 0.033},
            ),
        )
    )
