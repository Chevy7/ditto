"""Data 数据源配置."""

import hashlib
import re
from datetime import date
from importlib.resources import files

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    Json,
    model_validator,
)


def verify_issuer_notice(digest: str) -> None:
    """Verify the bundled original used to adjudicate a historical market fact."""
    if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise ValueError("invalid issuer notice digest")
    path = files("ditto_data.services").joinpath("issuer_notices", f"{digest}.pdf")
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("issuer restructuring notice missing or checksum mismatch")


class StockDistributionTerms(BaseModel):
    """Issuer-declared tax facts matched to one exact implemented distribution."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    source_ticker: str
    record_date: date
    ex_date: date
    listing_date: date
    bonus_ratio: float = Field(ge=0, allow_inf_nan=False)
    capitalization_ratio: float = Field(ge=0, allow_inf_nan=False)
    taxable_share_income: float = Field(ge=0, allow_inf_nan=False)
    announcement_date: date
    basis_url: HttpUrl


class StockStatusCoverageRuling(BaseModel):
    """
    Declared provider-coverage gap for daily stock status (票 local-043 第七层).

    BSE 移植族（精选层转北交）在北交所开市后、bak_basic 开始覆盖之前的
    status 缺口：该段「有 bar=有成交=非停牌」按事实归一化对偶（local-040
    已立「无 bar⇒停牌」）合成非停牌行；清单逐标的钉 ``coverage_from``
    （源端首个覆盖日），清单外/期外保持 fail-closed。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_ticker: str
    coverage_from: date
    basis: str


class DividendDistributionRuling(BaseModel):
    """
    Adjudicated handling for one implemented dividend row lacking an ex date.

    源端「实施」行缺 ex_dividend_date 的两类裁决（票 local-027）：重整/
    定向转增、误标或未实施的事件不向老股东除权分配（``ex_date`` 留空=
    非持有人分配，消费端剔除该行）；按公告溯源确认除权日的事件回填
    ``ex_date``。两种裁决都以公告为知识锚，消费端 fail-closed 不放松。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    source_ticker: str
    announcement_date: date
    # 行锚：record_date 非空按 (source_ticker, record_date) 匹配；record
    # 缺失的行退回 (source_ticker, effective_from) 公告锚。
    record_date: date | None = None
    # None = 裁决为非持有人分配（剔除该行）；日期 = 回填除权除息日。
    ex_date: date | None = None
    # 证据引用（adj_factor 跳变、新浪分红配股表、年报不分配决议等）。
    basis: str


class IssuerNotice(BaseModel):
    """Dated original retained for one issuer ruling."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    notice_date: date
    observed_at: AwareDatetime
    notice_url: HttpUrl
    notice_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @property
    def source_snapshot_id(self) -> str:
        """Identity of the issuer's independently retained notice."""
        return f"cninfo:issuer-disclosure:sha256:{self.notice_sha256}"

    def verify_notice(self) -> None:
        """Authenticate the retained disclosure before applying its accounting terms."""
        verify_issuer_notice(self.notice_sha256)


class SuspendedStockReference(IssuerNotice):
    """Issuer reference for a restructuring without shareholder rights."""

    anchor_date: date
    anchor_close: float = Field(gt=0, allow_inf_nan=False)
    prior_session: date
    reference_close: float = Field(gt=0, allow_inf_nan=False)


class IssuerCashDividend(IssuerNotice):
    """Cash-only terms transcribed from an implementation notice."""

    source_ticker: str
    report_date: date
    record_date: date
    ex_date: date
    pay_date: date
    cash_per_share: float = Field(gt=0, allow_inf_nan=False)
    reference_cash: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _validate_disclosure(self) -> "IssuerCashDividend":
        if not (
            self.report_date
            < self.notice_date
            < self.record_date
            < self.ex_date
            <= self.pay_date
            and self.reference_cash <= self.cash_per_share
        ):
            raise ValueError("invalid issuer cash dividend")
        return self


class DifferentialDistributionReference(IssuerNotice):
    """Issuer terms for an exchange reference diluted by nonparticipating shares."""

    source_ticker: str
    record_date: date
    ex_date: date
    listing_date: date | None = None
    pay_date: date
    cash_per_share: float = Field(gt=0, allow_inf_nan=False)
    share_ratio: float = Field(default=0, ge=0, allow_inf_nan=False)
    reference_cash: float = Field(gt=0, allow_inf_nan=False)
    reference_share_ratio: float = Field(default=0, ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _validate_disclosure(self) -> "DifferentialDistributionReference":
        if not (
            self.notice_date < self.record_date < self.ex_date <= self.pay_date
            and self.reference_cash < self.cash_per_share
            and (
                (
                    self.share_ratio == self.reference_share_ratio == 0
                    and self.listing_date is None
                )
                or (
                    self.listing_date is not None
                    and self.ex_date <= self.listing_date
                    and 0 < self.reference_share_ratio < self.share_ratio
                )
            )
        ):
            raise ValueError("invalid differential distribution reference")
        return self


class RestructuringOpeningReference(IssuerNotice):
    """Published opening reference and its prior traded close."""

    anchor_date: date
    anchor_close: float = Field(gt=0, allow_inf_nan=False)
    reference_close: float = Field(gt=0, allow_inf_nan=False)


class NonholderDistribution(IssuerNotice):
    """A capital increase distributed entirely to creditors or plan investors."""

    record_date: date
    # Raw provider row identity; restricted shares may only reach the administrator.
    provider_listing_date: date
    provider_share_ratio: float = Field(gt=0, allow_inf_nan=False)
    opening_reference: RestructuringOpeningReference | None = None


class DividendAmountRuling(BaseModel):
    """
    Adjudicated economic variants for one same-event conflict group (local-030).

    同事件（同 ex 除权日）经济事实变体冲突的逐事件裁决：公告修订撤回
    （002709 0.1→0.3）、精度对（公告圆整 vs 实施精确值）、每 10 股誊抄
    （689009 ×10）、分批宣告多笔（601318 年报+特别合计=跳变）、公告合并
    （601088 0.46+2.51→2.97）。``keep`` 为裁定保留的 (gross, ratio) 变体
    （相对容差匹配），缺席变体剔除；裁决锚不到任何行=响亮失败（防 typo）。
    空 ``keep``=裁定非应付事件（重整非持有人分配/净负腿不可表示等），
    整组剔除（票 #766 残留清偿）。``share_listing_date``/``ratio_override``
    对保留后的送转行做事实修正（公告权威，仅 ratio>0 行生效）。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    source_ticker: str
    ex_date: date
    # 裁定保留的变体：(gross_dividend_per_share, stock_dividend_ratio) 对；
    # 多元组=同除权日的多笔应付；空元组=整组剔除（裁定非应付事件）。
    keep: tuple[tuple[float, float], ...] = ()
    # 送转行上市日修正（公告权威；如 600634 2014-05-20）。
    share_listing_date: date | None = None
    # 送转比修正（持有人实得口径，重整总转增比≠分配比；如 000981
    # 12.291177/10）：置 ratio=capitalization=value、bonus=0（纯转增形）。
    ratio_override: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    # 实施公告日修正（公告权威；源端 imp==record/imp==ex 或晚于登记日的
    # 噪声形态，真实公告日以公告原文/早期变体为准，须早于登记日）。
    announcement_date: date | None = None
    # 证据引用（adj_factor 除权跳变反推、精度对差值、公告合并链等）。
    suspension_reference: SuspendedStockReference | None = None
    nonholder_distribution: NonholderDistribution | None = None
    basis: str

    @property
    def issuer_notice(self) -> IssuerNotice | None:
        """Original proving the ruling, including the local receipt cutoff."""
        return self.nonholder_distribution or self.suspension_reference

    @model_validator(mode="after")
    def _overrides_require_kept_share_rows(self) -> "DividendAmountRuling":
        exclusion = self.nonholder_distribution
        if exclusion and (
            self.keep
            or self.suspension_reference
            or not (
                exclusion.notice_date
                < exclusion.record_date
                < self.ex_date
                <= exclusion.provider_listing_date
            )
        ):
            raise ValueError(
                "nonholder notice, record, ex and listing dates must be ordered"
            )
        proof = exclusion.opening_reference if exclusion else None
        if (
            proof
            and exclusion
            and not (
                proof.anchor_date
                <= exclusion.record_date
                <= proof.notice_date
                <= self.ex_date
            )
        ):
            raise ValueError("opening reference must be dated by the ex session")
        reference = self.suspension_reference
        if reference and (
            self.keep
            or not (
                reference.anchor_date <= reference.prior_session < self.ex_date
                and reference.notice_date < self.ex_date
            )
        ):
            raise ValueError(
                "issuer reference requires prior facts and zero shareholder rights"
            )
        if not self.keep and (
            self.share_listing_date or self.ratio_override or self.announcement_date
        ):
            raise ValueError(
                "dividend amount ruling overrides require kept share variants"
            )
        # 对抗轴 F2：ratio_override 会覆盖全部保留的送转行——多元组送转
        # keep 叠加 override=同一除权日送转比双计，配置层拒收。
        if self.ratio_override is not None:
            share_keeps = [kr for _, kr in self.keep if kr > 0]
            if len(share_keeps) != 1:
                raise ValueError(
                    "dividend amount ruling ratio_override requires exactly one "
                    + "share-bearing keep variant"
                )
        return self


class DataSourceSettings(BaseModel):
    """数据源配置."""

    model_config = ConfigDict(extra="ignore")

    # HTTP 配置
    http_base_url: str = Field(default="http://api.tushare.pro")
    tushare_license_reference: str | None = Field(
        default=None,
        description="Source terms or entitlement reference; None means not recorded",
    )
    http_timeout: float = Field(default=30.0, ge=1.0, le=300.0)

    # 重试配置
    retry_max_attempts: int = Field(default=3, ge=1, le=10)
    retry_multiplier: float = Field(default=1.0, ge=0.1)
    retry_min_wait: float = Field(default=1.0, ge=0.1)
    retry_max_wait: float = Field(default=10.0, ge=1.0)

    # 限流配置
    rate_limit_profile: str = Field(default="free")
    rate_limit_global_rate: int | None = Field(default=None)
    rate_limit_daily_rate: int | None = Field(default=None)
    # 日配额覆盖（次/天，官方直连档位默认 100000；None = 沿用档位默认）
    rate_limit_daily_quota: int | None = Field(default=None)

    # Supplementary issuer evidence, captured in each dividend source payload.
    stock_distribution_terms: (
        Json[tuple[StockDistributionTerms, ...]] | tuple[StockDistributionTerms, ...]
    ) = ()

    # Adjudicated rulings for implemented dividend rows lacking an ex date
    # (票 local-027):非持有人分配剔除或按公告溯源的除权日回填。
    dividend_distribution_rulings: (
        Json[tuple[DividendDistributionRuling, ...]]
        | tuple[DividendDistributionRuling, ...]
    ) = ()

    # Adjudicated economic variants for same-event conflict groups (票
    # local-030):修订撤回/精度对/誊写/多笔合计/公告合并的逐事件保留清单。
    dividend_amount_rulings: (
        Json[tuple[DividendAmountRuling, ...]] | tuple[DividendAmountRuling, ...]
    ) = ()

    # Declared per-ticker status coverage gaps (票 local-043 第七层): BSE
    # 移植族 bak_basic 覆盖前缺口段按「有 bar⇒非停牌」合成，期外 fail-closed。
    stock_status_coverage_rulings: (
        Json[tuple[StockStatusCoverageRuling, ...]]
        | tuple[StockStatusCoverageRuling, ...]
    ) = ()

    # Token
    tushare_token: str = Field(default="")

    # FRED API key (美国宏观数据)
    fred_api_key: str = Field(default="")

    # fuyao（同花顺开源金融数据，冗余源）
    fuyao_api_key: str = Field(default="")
    fuyao_base_url: str = Field(default="https://fuyao.aicubes.cn")

    # 新浪外盘期货（免费公开无 key，#436）：显式启用而非按缺 key 跳过；
    # 无 SLA，源故障由复合源合同显式报错。
    sina_enabled: bool = Field(default=True)
    sina_base_url: str = Field(default="https://stock2.finance.sina.com.cn")


__all__ = ["DataSourceSettings", "DividendDistributionRuling"]
