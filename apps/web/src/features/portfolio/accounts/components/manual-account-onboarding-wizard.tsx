import { useQueryClient } from "@tanstack/react-query";
import { useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { describeApiError } from "@/lib/api-error-text";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import {
	commitAccountOnboarding,
	type OnboardingCommitResponse,
	type OnboardingLotRequest,
	type OnboardingPreviewResponse,
	previewAccountOnboarding,
} from "../../api/manual-accounts";
import { tradingKeys } from "../../api/query-keys";

const INPUT_CLASS =
	"h-8 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-2 font-data text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus) disabled:opacity-60";

export interface OnboardingLotDraftRow {
	readonly id: string;
	readonly ticker: string;
	readonly shares: string;
	readonly unitCost: string;
	readonly acquiredDate: string;
	readonly holdingPeriodTier: "" | "lte_1m" | "gt_1m_lte_1y" | "gt_1y";
	readonly holdingTierAsOfDate: string;
	readonly cumTaxableDivPerShare: string;
	readonly dividendBasisStatus: "verified" | "tier_only" | "unknown";
}

function emptyLotRow(id: string): OnboardingLotDraftRow {
	return {
		id,
		ticker: "",
		shares: "",
		unitCost: "",
		acquiredDate: "",
		holdingPeriodTier: "",
		holdingTierAsOfDate: "",
		cumTaxableDivPerShare: "",
		dividendBasisStatus: "unknown",
	};
}

function nextAccountId(): string {
	return `manual-${crypto.randomUUID()}`;
}

export function validateOnboardingLotRow(row: OnboardingLotDraftRow, cutoffDate: string): Record<string, string> {
	const errs: Record<string, string> = {};
	const ticker = row.ticker.trim();
	if (!ticker || !/^[0-9A-Za-z.]{4,12}$/.test(ticker)) {
		errs["ticker"] = "证券代码格式无效（如 600519.SH 或 000001）";
	}
	const sharesNum = Number(row.shares.trim());
	if (!row.shares.trim() || !Number.isFinite(sharesNum) || sharesNum <= 0) {
		errs["shares"] = "股数必须为正数";
	}
	const costNum = Number(row.unitCost.trim());
	if (row.unitCost.trim() === "" || !Number.isFinite(costNum) || costNum < 0) {
		errs["unitCost"] = "成本单价须为非负数字";
	}
	if (row.acquiredDate.trim()) {
		if (!isValidIsoCalendarDate(row.acquiredDate.trim())) {
			errs["acquiredDate"] = "取得日格式须为合法 YYYY-MM-DD";
		} else if (cutoffDate && row.acquiredDate.trim() > cutoffDate) {
			errs["acquiredDate"] = `真实取得日不得晚于对账单截止日 ${cutoffDate}`;
		}
	}
	if (row.holdingTierAsOfDate.trim()) {
		if (!isValidIsoCalendarDate(row.holdingTierAsOfDate.trim())) {
			errs["holdingTierAsOfDate"] = "档位观察日格式无效";
		} else if (cutoffDate && row.holdingTierAsOfDate.trim() > cutoffDate) {
			errs["holdingTierAsOfDate"] = `档位观察日不得晚于截止日 ${cutoffDate}`;
		}
	}
	if (row.cumTaxableDivPerShare.trim()) {
		const divNum = Number(row.cumTaxableDivPerShare.trim());
		if (!Number.isFinite(divNum) || divNum < 0) {
			errs["cumTaxableDivPerShare"] = "每股累计应税红利须为非负数字";
		}
	}
	if (row.dividendBasisStatus === "verified") {
		if (!row.acquiredDate.trim() && !errs["acquiredDate"]) {
			errs["acquiredDate"] = "已核实税基必须填写真实取得日";
		}
		if (row.cumTaxableDivPerShare.trim() === "" && !errs["cumTaxableDivPerShare"]) {
			errs["cumTaxableDivPerShare"] = "已核实税基须填每股累计应税红利（无分红填 0）";
		}
	} else if (row.dividendBasisStatus === "tier_only" && !row.holdingPeriodTier) {
		errs["holdingPeriodTier"] = "仅期限档位须选择持有档位";
	}
	return errs;
}

export function parsePastedLots(text: string): OnboardingLotDraftRow[] {
	const lines = text
		.split(/\r?\n/)
		.map((l) => l.trim())
		.filter((l) => l.length > 0);
	const out: OnboardingLotDraftRow[] = [];
	for (const line of lines) {
		const cols = line.split(/[\t,]+/).map((c) => c.trim());
		if (cols.length < 3) continue;
		const first = (cols[0] ?? "").toLowerCase();
		if (first === "ticker" || first === "证券" || first === "代码") continue;
		const acquiredDate = cols[3] ?? "";
		const rawCumDiv = cols[4] ?? "";
		const parsedCumDiv = rawCumDiv === "" ? NaN : Number(rawCumDiv);
		const hasValidCumDiv = rawCumDiv !== "" && Number.isFinite(parsedCumDiv) && parsedCumDiv >= 0;
		out.push({
			...emptyLotRow(crypto.randomUUID()),
			ticker: cols[0] ?? "",
			shares: cols[1] ?? "",
			unitCost: cols[2] ?? "",
			acquiredDate,
			cumTaxableDivPerShare: rawCumDiv,
			dividendBasisStatus: acquiredDate && hasValidCumDiv ? "verified" : "unknown",
		});
	}
	return out;
}

export interface ManualAccountOnboardingWizardProps {
	readonly defaultCutoffDate: string;
	readonly onCompleted?: ((accountId: string, openStatementImport: boolean) => void) | undefined;
}

/**
 * 3-step Day-0 Manual Account Onboarding Wizard (`C3.3` & `C3.4`):
 * - Step 1: Account name, cutoff date, opening cash (`0` allowed, zero write).
 * - Step 2: Multi-lot `PositionLot` table + TSV/CSV paste + per-row `onBlur` validation.
 * - Step 3: Zero-write server dry-run preview (missing quotes stay null, never cost-substituted),
 *   atomic single-tx commit with stable `Idempotency-Key`, elapsed timer, and statement handoff.
 */
export function ManualAccountOnboardingWizard({ defaultCutoffDate, onCompleted }: ManualAccountOnboardingWizardProps) {
	const queryClient = useQueryClient();
	const startedAtRef = useRef<number>(Date.now());
	const [accountId] = useState(nextAccountId);
	const commitIdempotencyKeyRef = useRef<{ readonly digest: string; readonly key: string } | null>(null);

	const [step, setStep] = useState<1 | 2 | 3>(1);
	const [name, setName] = useState("");
	const [cutoffDate, setCutoffDate] = useState(defaultCutoffDate);
	const [openingCash, setOpeningCash] = useState("0");
	const [step1Errors, setStep1Errors] = useState<Record<string, string>>({});

	const [pasteText, setPasteText] = useState("");
	const [lots, setLots] = useState<OnboardingLotDraftRow[]>([]);
	const [rowErrors, setRowErrors] = useState<Record<string, Record<string, string>>>({});

	const [preview, setPreview] = useState<OnboardingPreviewResponse | null>(null);
	const [commitReceipt, setCommitReceipt] = useState<OnboardingCommitResponse | null>(null);
	const [elapsedSec, setElapsedSec] = useState<number | null>(null);
	const [busy, setBusy] = useState(false);
	const [errorMsg, setErrorMsg] = useState<string | null>(null);

	const validateStep1 = (): boolean => {
		const errs: Record<string, string> = {};
		if (!name.trim()) {
			errs["name"] = "请填写账户名称";
		}
		if (!cutoffDate || !isValidIsoCalendarDate(cutoffDate)) {
			errs["cutoffDate"] = "请选择合法的对账单截止日";
		}
		const rawCash = openingCash.trim();
		const numCash = rawCash === "" ? 0 : Number(rawCash);
		if (rawCash !== "" && (!Number.isFinite(numCash) || numCash < 0)) {
			errs["openingCash"] = "期初可用现金不得为负数（0 元合法）";
		}
		setStep1Errors(errs);
		return Object.keys(errs).length === 0;
	};

	const buildLotRequests = (): OnboardingLotRequest[] =>
		lots.map((row, idx) => ({
			row_index: idx + 1,
			ticker: row.ticker.trim(),
			shares: row.shares.trim() || "0",
			unit_cost: row.unitCost.trim() || "0",
			acquired_date: row.acquiredDate.trim() || null,
			holding_period_tier: row.holdingPeriodTier || null,
			holding_tier_as_of_date: row.holdingTierAsOfDate.trim() || null,
			cum_taxable_div_per_share: row.cumTaxableDivPerShare.trim() || null,
			dividend_basis_status: row.dividendBasisStatus,
		}));

	const handleRunPreview = async () => {
		if (!validateStep1()) {
			setStep(1);
			return;
		}
		const nextRowErrors: Record<string, Record<string, string>> = {};
		for (const row of lots) {
			const e = validateOnboardingLotRow(row, cutoffDate);
			if (Object.keys(e).length > 0) {
				nextRowErrors[row.id] = e;
			}
		}
		setRowErrors(nextRowErrors);
		if (Object.keys(nextRowErrors).length > 0) {
			setErrorMsg("部分持仓批次存在格式或日期错误，已定位到对应行且保留其他输入。");
			return;
		}

		setBusy(true);
		setErrorMsg(null);
		try {
			const res = await previewAccountOnboarding({
				account_id: accountId,
				name: name.trim(),
				currency: "CNY",
				cutoff_date: cutoffDate,
				opening_cash: openingCash.trim() || "0",
				lots: buildLotRequests(),
			});
			setPreview(res);
			if (res.errors.length > 0) {
				const mapped: Record<string, Record<string, string>> = {};
				const accountErrs: string[] = [];
				const fieldKeyMap: Readonly<Record<string, string>> = {
					unit_cost: "unitCost",
					acquired_date: "acquiredDate",
					holding_period_tier: "holdingPeriodTier",
					holding_tier_as_of_date: "holdingTierAsOfDate",
					cum_taxable_div_per_share: "cumTaxableDivPerShare",
				};
				for (const item of res.errors) {
					if (item.row_index === null || item.row_index === undefined) {
						accountErrs.push(`${item.field}: ${item.reason}`);
						continue;
					}
					const targetRow = lots[item.row_index - 1];
					const mappedField = fieldKeyMap[item.field] ?? item.field;
					if (targetRow) {
						mapped[targetRow.id] = {
							...mapped[targetRow.id],
							[mappedField]: item.reason,
						};
					} else {
						accountErrs.push(`第 ${item.row_index} 行 ${item.field}: ${item.reason}`);
					}
				}
				if (accountErrs.length > 0) {
					setErrorMsg(accountErrs.join("；"));
				}
				setRowErrors((prev) => ({ ...prev, ...mapped }));
			}
			setStep(3);
		} catch (err) {
			setErrorMsg(`预览失败：${describeApiError(err)}`);
		} finally {
			setBusy(false);
		}
	};

	const handleCommit = async () => {
		if (!preview?.can_commit) return;
		setBusy(true);
		setErrorMsg(null);
		try {
			if (!commitIdempotencyKeyRef.current || commitIdempotencyKeyRef.current.digest !== preview.preview_digest) {
				commitIdempotencyKeyRef.current = {
					digest: preview.preview_digest,
					key: `onboarding:${accountId}:${preview.preview_digest.slice(0, 16)}`,
				};
			}
			const receipt = await commitAccountOnboarding(
				{
					account_id: accountId,
					name: name.trim(),
					currency: "CNY",
					cutoff_date: cutoffDate,
					opening_cash: openingCash.trim() || "0",
					lots: buildLotRequests(),
					expected_preview_digest: preview.preview_digest,
					actor: "local-user",
				},
				commitIdempotencyKeyRef.current.key,
			);
			setCommitReceipt(receipt);
			setElapsedSec(Number(((Date.now() - startedAtRef.current) / 1000).toFixed(1)));
			void queryClient.invalidateQueries({ queryKey: tradingKeys.manualAccounts() });
		} catch (err) {
			setErrorMsg(`原子建账提交失败（未留下半个账户）：${describeApiError(err)}`);
		} finally {
			setBusy(false);
		}
	};

	const updateRow = (id: string, patch: Partial<OnboardingLotDraftRow>) => {
		setLots((prev) => prev.map((r) => (r.id === id ? { ...r, ...patch } : r)));
	};

	const blurValidateRow = (row: OnboardingLotDraftRow) => {
		const errs = validateOnboardingLotRow(row, cutoffDate);
		setRowErrors((prev) => {
			if (Object.keys(errs).length === 0) {
				const copy = { ...prev };
				delete copy[row.id];
				return copy;
			}
			return { ...prev, [row.id]: errs };
		});
	};

	const stepLabels = useMemo(
		() => [
			{ id: 1 as const, label: "1. 账户与截止日" },
			{ id: 2 as const, label: "2. 持仓批次" },
			{ id: 3 as const, label: "3. 零写入预览与入账" },
		],
		[],
	);

	return (
		<section
			aria-label="存量账户三步建账向导"
			data-testid="manual-onboarding-wizard"
			className="space-y-3 bg-(--surface-canvas) p-4 text-xs"
		>
			<header className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2">
				<div>
					<h2 className="text-sm font-semibold text-(--text-primary)">Day-0 存量账户建账向导（零写入预览）</h2>
					<p className="text-(--text-secondary)">
						期初现金 0 元合法；所有持仓保留真实取得日与分红税基依据，提交前不写数据库。
					</p>
				</div>
				<nav aria-label="建账步骤" className="flex items-center gap-1.5">
					{stepLabels.map((item) => (
						<span
							key={item.id}
							className={`rounded-(--radius-2) border px-2 py-0.5 font-medium ${
								step === item.id
									? "border-(--brand-accent) bg-(--brand-accent-subtle) text-(--brand-accent-stamp-fg)"
									: "border-(--border-subtle) text-(--text-tertiary)"
							}`}
						>
							{item.label}
						</span>
					))}
				</nav>
			</header>

			{errorMsg && (
				<div
					role="alert"
					data-testid="onboarding-error-banner"
					className="rounded-(--radius-2) border border-(--status-danger-fg)/40 bg-(--status-danger-bg) px-3 py-2 text-(--status-danger-fg)"
				>
					{errorMsg}
				</div>
			)}

			{step === 1 && !commitReceipt && (
				<div className="grid gap-3 sm:grid-cols-3">
					<label className="grid gap-1 text-(--text-secondary)">
						账户名称
						<input
							aria-label="向导账户名称"
							data-testid="onboarding-account-name"
							value={name}
							placeholder="例如：主实盘账户"
							onChange={(e) => setName(e.currentTarget.value)}
							onBlur={() => validateStep1()}
							className={INPUT_CLASS}
						/>
						{step1Errors["name"] && (
							<span className="text-(--status-danger-fg)" data-testid="onboarding-err-name">
								{step1Errors["name"]}
							</span>
						)}
					</label>

					<div className="grid gap-1 text-(--text-secondary)">
						<span>对账单截止日</span>
						<DittoDateInput
							ariaLabel="对账单截止日"
							value={cutoffDate}
							onChange={(val) => setCutoffDate(val)}
							className="w-full"
						/>
						{step1Errors["cutoffDate"] && (
							<span className="text-(--status-danger-fg)">{step1Errors["cutoffDate"]}</span>
						)}
					</div>

					<label className="grid gap-1 text-(--text-secondary)">
						期初可用现金（元，0 合法）
						<input
							aria-label="期初可用现金"
							data-testid="onboarding-opening-cash"
							inputMode="decimal"
							value={openingCash}
							onChange={(e) => setOpeningCash(e.currentTarget.value)}
							onBlur={() => validateStep1()}
							className={INPUT_CLASS}
						/>
						{step1Errors["openingCash"] && (
							<span className="text-(--status-danger-fg)" data-testid="onboarding-err-opening-cash">
								{step1Errors["openingCash"]}
							</span>
						)}
					</label>

					<div className="sm:col-span-3 flex justify-end gap-2 border-t border-(--border-subtle) pt-2">
						<Button
							type="button"
							size="sm"
							data-testid="onboarding-next-step2"
							onClick={() => {
								if (validateStep1()) setStep(2);
							}}
						>
							下一步：粘贴持仓批次
						</Button>
					</div>
				</div>
			)}

			{step === 2 && !commitReceipt && (
				<div className="space-y-3">
					<div className="space-y-1.5">
						<label className="grid gap-1 text-(--text-secondary)">
							批量粘贴持仓批次（每行：代码, 股数, 成本单价, 真实取得日 YYYY-MM-DD,
							可选每股累计应税红利；支持逗号/制表符）
							<textarea
								aria-label="粘贴持仓批次"
								data-testid="onboarding-paste-textarea"
								rows={3}
								value={pasteText}
								onChange={(e) => setPasteText(e.currentTarget.value)}
								placeholder={"600519.SH,200,9.50,2026-11-20,0\n600519.SH,100,8.00,2025-09-01"}
								className="rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) p-2 font-data text-xs text-(--text-primary)"
							/>
						</label>
						<div className="flex flex-wrap items-center gap-2">
							<Button
								type="button"
								size="xs"
								variant="outline"
								data-testid="onboarding-parse-paste-btn"
								onClick={() => {
									const parsed = parsePastedLots(pasteText);
									if (parsed.length > 0) {
										setLots((prev) => [...prev, ...parsed]);
										setPasteText("");
									}
								}}
							>
								解析追加到批次表
							</Button>
							<Button
								type="button"
								size="xs"
								variant="outline"
								data-testid="onboarding-add-row-btn"
								onClick={() => setLots((prev) => [...prev, emptyLotRow(crypto.randomUUID())])}
							>
								+ 新增单行批次
							</Button>
						</div>
					</div>

					<div className="overflow-x-auto border-y border-(--border-subtle)">
						<table className="w-full border-collapse text-left font-data">
							<thead>
								<tr className="border-b border-(--border-subtle) text-(--text-tertiary)">
									<th className="py-1.5 pr-2 font-normal">#</th>
									<th className="px-1.5 py-1.5 font-normal">证券代码</th>
									<th className="px-1.5 py-1.5 font-normal">股数</th>
									<th className="px-1.5 py-1.5 font-normal">成本单价</th>
									<th className="px-1.5 py-1.5 font-normal">真实取得日</th>
									<th className="px-1.5 py-1.5 font-normal">每股累计应税红利</th>
									<th className="px-1.5 py-1.5 font-normal">持有档位（无确日）</th>
									<th className="px-1.5 py-1.5 font-normal">分红税基状态</th>
									<th className="py-1.5 pl-1.5 font-normal">操作</th>
								</tr>
							</thead>
							<tbody className="divide-y divide-(--border-subtle)/60">
								{lots.length === 0 ? (
									<tr>
										<td colSpan={9} className="py-3 text-center text-(--text-tertiary)">
											暂无持仓批次（可纯现金建账或上方粘贴批次）。
										</td>
									</tr>
								) : (
									lots.map((row, idx) => {
										const errs = rowErrors[row.id] ?? {};
										return (
											<tr key={row.id} data-testid={`onboarding-lot-row-${idx + 1}`}>
												<td className="py-1.5 pr-2 text-(--text-tertiary)">{idx + 1}</td>
												<td className="px-1.5 py-1.5">
													<input
														aria-label={`第 ${idx + 1} 行证券代码`}
														value={row.ticker}
														onChange={(e) => updateRow(row.id, { ticker: e.currentTarget.value })}
														onBlur={() => blurValidateRow(row)}
														className={`${INPUT_CLASS} w-28`}
													/>
													{errs["ticker"] && (
														<p
															className="mt-0.5 text-(--status-danger-fg)"
															data-testid={`onboarding-lot-err-${idx + 1}-ticker`}
														>
															{errs["ticker"]}
														</p>
													)}
												</td>
												<td className="px-1.5 py-1.5">
													<input
														aria-label={`第 ${idx + 1} 行股数`}
														value={row.shares}
														onChange={(e) => updateRow(row.id, { shares: e.currentTarget.value })}
														onBlur={() => blurValidateRow(row)}
														className={`${INPUT_CLASS} w-20`}
													/>
													{errs["shares"] && (
														<p
															className="mt-0.5 text-(--status-danger-fg)"
															data-testid={`onboarding-lot-err-${idx + 1}-shares`}
														>
															{errs["shares"]}
														</p>
													)}
												</td>
												<td className="px-1.5 py-1.5">
													<input
														aria-label={`第 ${idx + 1} 行成本单价`}
														value={row.unitCost}
														onChange={(e) => updateRow(row.id, { unitCost: e.currentTarget.value })}
														onBlur={() => blurValidateRow(row)}
														className={`${INPUT_CLASS} w-20`}
													/>
													{errs["unitCost"] && (
														<p
															className="mt-0.5 text-(--status-danger-fg)"
															data-testid={`onboarding-lot-err-${idx + 1}-cost`}
														>
															{errs["unitCost"]}
														</p>
													)}
												</td>
												<td className="px-1.5 py-1.5">
													<input
														aria-label={`第 ${idx + 1} 行真实取得日`}
														placeholder="YYYY-MM-DD"
														value={row.acquiredDate}
														onChange={(e) => updateRow(row.id, { acquiredDate: e.currentTarget.value })}
														onBlur={() => blurValidateRow(row)}
														className={`${INPUT_CLASS} w-28`}
													/>
													{errs["acquiredDate"] && (
														<p
															className="mt-0.5 text-(--status-danger-fg)"
															data-testid={`onboarding-lot-err-${idx + 1}-date`}
														>
															{errs["acquiredDate"]}
														</p>
													)}
												</td>
												<td className="px-1.5 py-1.5">
													<div className="flex items-center gap-1">
														<input
															aria-label={`第 ${idx + 1} 行每股累计应税红利`}
															placeholder="无分红填 0"
															inputMode="decimal"
															value={row.cumTaxableDivPerShare}
															onChange={(e) => updateRow(row.id, { cumTaxableDivPerShare: e.currentTarget.value })}
															onBlur={() => blurValidateRow(row)}
															className={`${INPUT_CLASS} w-20`}
														/>
														{row.acquiredDate.trim() !== "" && row.cumTaxableDivPerShare.trim() === "" && (
															<button
																type="button"
																onClick={() => {
																	const nextRow: OnboardingLotDraftRow = {
																		...row,
																		cumTaxableDivPerShare: "0",
																		dividendBasisStatus: "verified",
																	};
																	updateRow(row.id, {
																		cumTaxableDivPerShare: "0",
																		dividendBasisStatus: "verified",
																	});
																	blurValidateRow(nextRow);
																}}
																className="shrink-0 rounded border border-(--border-subtle) px-1 py-0.5 text-xs text-(--text-secondary) hover:text-(--text-primary)"
															>
																填0核实
															</button>
														)}
													</div>
													{errs["cumTaxableDivPerShare"] && (
														<p
															className="mt-0.5 text-(--status-danger-fg)"
															data-testid={`onboarding-lot-err-${idx + 1}-cum-div`}
														>
															{errs["cumTaxableDivPerShare"]}
														</p>
													)}
												</td>
												<td className="px-1.5 py-1.5">
													<div className="flex flex-col gap-1">
														<select
															aria-label={`第 ${idx + 1} 行持有期限档位`}
															value={row.holdingPeriodTier}
															onChange={(e) => {
																const val = e.currentTarget.value;
																updateRow(row.id, {
																	holdingPeriodTier:
																		val === "lte_1m" || val === "gt_1m_lte_1y" || val === "gt_1y" ? val : "",
																});
															}}
															className={INPUT_CLASS}
														>
															<option value="">有确日</option>
															<option value="lte_1m">≤1 月</option>
															<option value="gt_1m_lte_1y">1 月~1 年</option>
															<option value="gt_1y">&gt;1 年</option>
														</select>
														{errs["holdingPeriodTier"] && (
															<p className="text-(--status-danger-fg)">{errs["holdingPeriodTier"]}</p>
														)}
														{(row.dividendBasisStatus === "tier_only" || row.holdingPeriodTier !== "") && (
															<input
																aria-label={`第 ${idx + 1} 行档位观察日`}
																placeholder={cutoffDate || "YYYY-MM-DD"}
																value={row.holdingTierAsOfDate}
																onChange={(e) => updateRow(row.id, { holdingTierAsOfDate: e.currentTarget.value })}
																onBlur={() => blurValidateRow(row)}
																className={`${INPUT_CLASS} w-28`}
															/>
														)}
													</div>
												</td>
												<td className="px-1.5 py-1.5">
													<select
														aria-label={`第 ${idx + 1} 行分红税基状态`}
														value={row.dividendBasisStatus}
														onChange={(e) => {
															const val = e.currentTarget.value;
															updateRow(row.id, {
																dividendBasisStatus: val === "tier_only" || val === "unknown" ? val : "verified",
															});
														}}
														className={INPUT_CLASS}
													>
														<option value="verified">已核实</option>
														<option value="tier_only">仅档位待补</option>
														<option value="unknown">未知待补</option>
													</select>
												</td>
												<td className="py-1.5 pl-1.5">
													<button
														type="button"
														onClick={() => setLots((prev) => prev.filter((r) => r.id !== row.id))}
														className="text-(--text-tertiary) hover:text-(--status-danger-fg)"
													>
														移除
													</button>
												</td>
											</tr>
										);
									})
								)}
							</tbody>
						</table>
					</div>

					<div className="flex flex-wrap items-center justify-between gap-2">
						<Button type="button" size="sm" variant="outline" onClick={() => setStep(1)}>
							上一步
						</Button>
						<Button
							type="button"
							size="sm"
							data-testid="onboarding-preview-btn"
							disabled={busy}
							onClick={() => void handleRunPreview()}
						>
							{busy ? "正在零写入预检…" : "生成零写入预览"}
						</Button>
					</div>
				</div>
			)}

			{step === 3 && preview && !commitReceipt && (
				<div className="space-y-3" data-testid="onboarding-preview-panel">
					<div className="grid gap-2 border-y border-(--border-subtle) py-2 font-tabular sm:grid-cols-4">
						<div>
							<span className="text-(--text-tertiary)">期初现金</span>
							<p className="font-semibold text-(--text-primary)">
								¥{preview.opening_cash}
								{preview.skip_opening_cash_event ? "（跳过零额流水）" : ""}
							</p>
						</div>
						<div>
							<span className="text-(--text-tertiary)">总持股 / 总成本</span>
							<p className="font-semibold text-(--text-primary)">
								{preview.total_shares} 股 / ¥{preview.total_cost_cny}
							</p>
						</div>
						<div>
							<span className="text-(--text-tertiary)">参考总市值</span>
							<p className="font-semibold text-(--text-primary)">
								{preview.total_market_value_cny !== null
									? `¥${preview.total_market_value_cny}`
									: "缺价待补（不以成本充市值）"}
							</p>
						</div>
						<div>
							<span className="text-(--text-tertiary)">预估总权益</span>
							<p className="font-semibold text-(--text-primary)">
								{preview.estimated_equity_cny !== null ? `¥${preview.estimated_equity_cny}` : "缺价待补"}
							</p>
						</div>
					</div>

					{!preview.valuation_complete && preview.missing_quote_tickers.length > 0 && (
						<div
							role="alert"
							data-testid="onboarding-missing-quote-warning"
							className="rounded-(--radius-2) border border-(--status-warn-fg)/40 bg-(--status-warn-bg) px-3 py-1.5 text-(--status-warn-fg)"
						>
							缺价限制：{preview.missing_quote_tickers.join("、")} 缺乏截至 {preview.cutoff_date}{" "}
							行情；不以成本价充当市值，相关权益、1R 与税额按缺项限制。
						</div>
					)}

					<div className="flex flex-wrap items-center justify-between gap-2 text-(--text-tertiary)">
						<span className="font-data">预览指纹：{preview.preview_digest.slice(0, 16)}</span>
						<div className="flex items-center gap-2">
							<Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => setStep(2)}>
								返回修改批次
							</Button>
							<Button
								type="button"
								size="sm"
								data-testid="onboarding-commit-btn"
								disabled={busy || !preview.can_commit}
								onClick={() => void handleCommit()}
							>
								{busy ? "原子入账中…" : "确认原子建账"}
							</Button>
						</div>
					</div>
				</div>
			)}

			{commitReceipt && (
				<div
					role="status"
					data-testid="onboarding-commit-receipt"
					className="space-y-2 rounded-(--radius-2) border border-(--status-ok-fg)/40 bg-(--status-ok-bg) p-3 text-(--status-ok-fg)"
				>
					<p className="font-semibold">
						建账成功{commitReceipt.replayed ? "（幂等重放回执）" : ""}：{commitReceipt.name}（截止日{" "}
						{commitReceipt.cutoff_date}）
					</p>
					<p className="font-data text-xs">
						写入期初事件 {commitReceipt.event_count} 条 · 批次 {commitReceipt.lot_count} 笔 · 耗时 {elapsedSec ?? 0}s
					</p>
					<div className="flex flex-wrap gap-2 pt-1">
						<Button
							type="button"
							size="sm"
							data-testid="onboarding-handoff-statement-btn"
							onClick={() => onCompleted?.(commitReceipt.account_id, true)}
						>
							继续导入首份交割单
						</Button>
						<Button
							type="button"
							size="sm"
							variant="outline"
							onClick={() => onCompleted?.(commitReceipt.account_id, false)}
						>
							打开账户账本
						</Button>
					</div>
				</div>
			)}
		</section>
	);
}
