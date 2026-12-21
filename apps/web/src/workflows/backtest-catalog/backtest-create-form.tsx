import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError } from "@/api/errors";
import { Button } from "@/components/ui/button";
import { createBacktestRun, fetchBacktestHistoricalPreview } from "@/features/backtest";
import { listStrategies, strategyKeys } from "@/features/strategies";
import { describeApiError } from "@/lib/api-error-text";
import { DATA_VERSION_ID_HTML_PATTERN, isValidDataVersionId } from "@/lib/data-version";

interface BacktestCreateFormProps {
	readonly strategyId?: string;
	readonly version?: number;
}

interface ConfirmedWindow {
	readonly startDate: string;
	readonly endDate: string;
	readonly dataVersionId: string;
	readonly originalFingerprint: string;
}

export function BacktestCreateForm({ strategyId: initialStrategyId = "", version = 0 }: BacktestCreateFormProps) {
	const storageKey = `ditto:backtest-draft:${initialStrategyId || "catalog"}`;
	const [saved, setSaved] = useState(() => {
		try {
			return new URLSearchParams(sessionStorage.getItem(storageKey) ?? "");
		} catch {
			return new URLSearchParams();
		}
	});
	const strategies = useQuery({
		queryKey: strategyKeys.list(),
		queryFn: () => listStrategies(),
		staleTime: 60_000,
	});
	const queryClient = useQueryClient();
	const [strategyId, setStrategyId] = useState(initialStrategyId || saved.get("strategyId") || "");
	const [strategyVersion, setStrategyVersion] = useState(Number(saved.get("strategyVersion") ?? version));
	const selectedStrategy = (strategies.data ?? []).find((entry) => entry.strategy_id === strategyId);
	const availableVersions = selectedStrategy
		? Array.from({ length: selectedStrategy.version }, (_, idx) => ({
				version: selectedStrategy.version - idx,
				lifecycleState: selectedStrategy.state,
			}))
		: [];
	const [startDate, setStartDate] = useState(saved.get("startDate") ?? "");
	const [endDate, setEndDate] = useState(saved.get("endDate") ?? "");
	const [initialCash, setInitialCash] = useState(saved.get("initialCash") ?? "1000000");
	const [allowExperimental, setAllowExperimental] = useState(saved.get("allowExperimental") === "true");
	const [historicalReconstruction, setHistoricalReconstruction] = useState(
		saved.get("historicalReconstruction") === "true",
	);
	const [dataVersionId, setDataVersionId] = useState(saved.get("dataVersionId") ?? "");
	const [confirmedWindow, setConfirmedWindow] = useState<ConfirmedWindow | null>(() => {
		const startDate = saved.get("confirmedStart");
		const endDate = saved.get("confirmedEnd");
		const dataVersionId = saved.get("pinnedVersion");
		const originalFingerprint = saved.get("originalFingerprint");
		return startDate && endDate && dataVersionId && originalFingerprint
			? { startDate, endDate, dataVersionId, originalFingerprint }
			: null;
	});
	const [storageError, setStorageError] = useState("");
	const submit = useMutation({
		mutationFn: createBacktestRun,
		onError: (error, input) => {
			if (!(error instanceof ApiError) || error.errorCode !== "BACKTEST_INPUT_REFUSED") return;
			setConfirmedWindow(null);
			try {
				const receipt = new URLSearchParams(sessionStorage.getItem(storageKey) ?? "");
				if (receipt.get("key") === input.idempotencyKey) {
					receipt.delete("key");
					receipt.delete("pinnedVersion");
					persist(receipt);
				}
			} catch {
				setStorageError("无法更新本次提交记录，请恢复浏览器存储后重试。");
			}
			void queryClient.invalidateQueries({ queryKey: ["backtests", "historical-coverage"] });
		},
		onSuccess: (result, input) => {
			try {
				const receipt = new URLSearchParams(sessionStorage.getItem(storageKey) ?? "");
				if (receipt.get("key") === input.idempotencyKey) {
					receipt.set("runId", result.runId);
					persist(receipt);
				}
			} catch {
				setStorageError("本次回测已创建，但浏览器无法保存入口；请从回测列表查找。");
			}
			void queryClient.invalidateQueries({ queryKey: ["backtests", "runs"] });
		},
	});
	function persist(value: URLSearchParams): boolean {
		try {
			sessionStorage.setItem(storageKey, value.toString());
			setSaved(value);
			setStorageError("");
			return true;
		} catch {
			setStorageError("无法保存本次提交记录，请恢复浏览器存储后重试。");
			return false;
		}
	}
	const runId = submit.data?.runId ?? saved.get("runId");
	const input = {
		strategyId,
		strategyVersion,
		startDate,
		endDate,
		initialCash: Number(initialCash),
		allowExperimental,
		...(dataVersionId ? { dataVersionId } : {}),
		...(historicalReconstruction ? { historicalReconstruction: true } : {}),
	};
	const originalFingerprint = JSON.stringify(input);
	const confirmation = confirmedWindow?.originalFingerprint === originalFingerprint ? confirmedWindow : null;
	const fingerprint = confirmation ? JSON.stringify({ ...input, confirmation }) : originalFingerprint;
	const key = saved.get("fingerprint") === fingerprint ? saved.get("key") : null;
	// Requests with a lost receipt must be able to replay their original key.
	const checkCoverage =
		!key &&
		!runId &&
		Boolean(strategyId) &&
		Number.isSafeInteger(strategyVersion) &&
		strategyVersion > 0 &&
		Boolean(startDate && endDate && startDate <= endDate) &&
		(!dataVersionId || isValidDataVersionId(dataVersionId));
	const coverageInput = {
		strategyId,
		strategyVersion,
		dataVersionId,
		historicalReconstruction,
		allowExperimental,
		startDate,
		endDate,
	};
	const coverageQuery = useQuery({
		queryKey: ["backtests", "historical-coverage", coverageInput],
		queryFn: () => fetchBacktestHistoricalPreview(coverageInput),
		enabled: checkCoverage,
		retry: false,
		staleTime: 0,
	});
	const coveragePending = checkCoverage && (coverageQuery.isPending || coverageQuery.isFetching);
	const preview = checkCoverage && !coveragePending && coverageQuery.isSuccess ? coverageQuery.data : undefined;
	const fullCheck = useMutation({ mutationFn: fetchBacktestHistoricalPreview });
	const previewIsAlternative = preview?.alternatives?.some((item) => item.data_version_id === preview.data_version_id);
	const fullInput =
		preview && !previewIsAlternative
			? { ...coverageInput, dataVersionId: preview.data_version_id, preview: false }
			: null;
	const fullCheckCurrent = fullInput !== null && JSON.stringify(fullInput) === JSON.stringify(fullCheck.variables);
	const coverage = fullCheckCurrent && fullCheck.isSuccess ? fullCheck.data : preview;
	const suggestion = coverage?.suggested_window;
	const coverageEnd = coverage?.end_date;
	const releaseName =
		coverage?.scope_key === "csi_a_share"
			? "A 股价格与执行"
			: coverage?.scope_key === "csi_etf_broad"
				? "ETF 价格与执行"
				: "策略样本池规范发布";
	const financialCoverage = coverage?.financial_coverage;
	const financialDecision =
		financialCoverage?.find((row) => row.candidate_count > 0 && row.common_count === 0) ?? financialCoverage?.[0];
	const endOutsideCoverage = Boolean(coverageEnd && (coverage?.effective_end_date ?? endDate) > coverageEnd);
	const candidateOnly = coverage?.alternatives?.some((item) => item.data_version_id === coverage.data_version_id);
	const coverageBlocked =
		!key && !confirmation && (!coverage?.eligible || endOutsideCoverage || (fullCheckCurrent && fullCheck.isPending));
	const published = (strategies.data ?? []).filter((entry) => entry.state !== "archived");
	const fieldClass = "mt-1 w-full rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-app) p-2";
	return (
		<form
			className="space-y-4 text-sm"
			onSubmit={(event) => {
				event.preventDefault();
				if (
					submit.isPending ||
					runId ||
					startDate > endDate ||
					coverageBlocked ||
					!Number.isSafeInteger(strategyVersion) ||
					strategyVersion <= 0
				)
					return;
				const idempotencyKey = key || crypto.randomUUID();
				const pinnedVersion = key
					? (saved.get("pinnedVersion") ?? dataVersionId)
					: (confirmation?.dataVersionId ?? coverage?.data_version_id);
				const attempt = new URLSearchParams({
					strategyId,
					strategyVersion: String(strategyVersion),
					startDate,
					endDate,
					initialCash,
					allowExperimental: String(allowExperimental),
					historicalReconstruction: String(historicalReconstruction),
					dataVersionId,
					fingerprint,
					key: idempotencyKey,
					...(pinnedVersion ? { pinnedVersion } : {}),
					...(confirmation
						? {
								confirmedStart: confirmation.startDate,
								confirmedEnd: confirmation.endDate,
								originalFingerprint,
							}
						: {}),
				});
				if (persist(attempt)) {
					submit.mutate({
						...input,
						...(pinnedVersion ? { dataVersionId: pinnedVersion } : {}),
						...(confirmation ? { confirmedWindow: confirmation } : {}),
						idempotencyKey,
					});
				}
			}}
		>
			<p className="text-xs text-(--color-foreground-secondary)">
				受限历史研究，严格历史未认证。报告列出证券池和来源，供核对样本选择及存活者偏差。信号和 Paper 须单独授权。
			</p>
			{strategies.error ? (
				<div role="alert">
					{describeApiError(strategies.error)}{" "}
					<Button type="button" variant="outline" onClick={() => void strategies.refetch()}>
						重试策略目录
					</Button>
				</div>
			) : null}
			<fieldset disabled={submit.isPending || Boolean(runId)} className="space-y-4">
				<label className="block">
					历史请求用途
					<select
						className={fieldClass}
						value={historicalReconstruction ? "reconstruction" : "limited"}
						onChange={(event) => setHistoricalReconstruction(event.target.value === "reconstruction")}
					>
						<option value="limited">受限历史研究 · 规范发布</option>
						<option value="reconstruction">普通历史重建 · 冻结留存事实</option>
					</select>
				</label>
				<p className="text-xs text-(--color-foreground-secondary)">
					受限历史和普通历史重建均固定规范发布。要回放受限停牌估值，请选择历史重建并填写该次发布的完整版本 ID。
					严格快照重放需要另外的已认证研究快照，本入口不授予该资格。
				</p>
				<label className="block">
					策略
					<select
						className={fieldClass}
						value={strategyId}
						disabled={Boolean(initialStrategyId)}
						onChange={(event) => {
							const next = event.currentTarget.value;
							setStrategyId(next);
							setStrategyVersion(published.find((entry) => entry.strategy_id === next)?.version ?? 0);
						}}
						required
					>
						{initialStrategyId ? <option value={initialStrategyId}>{initialStrategyId}</option> : null}
						<option value="">{strategies.isLoading ? "正在加载策略…" : "选择已发布策略"}</option>
						{published
							.filter((entry) => entry.strategy_id !== initialStrategyId)
							.map((entry) => (
								<option key={entry.strategy_id} value={entry.strategy_id}>
									{entry.name} · v{entry.version}
								</option>
							))}
					</select>
				</label>
				<label className="block">
					策略版本
					<select
						className={fieldClass}
						value={strategyVersion || ""}
						required
						onChange={(event) => setStrategyVersion(Number(event.currentTarget.value))}
					>
						<option value="">选择明确版本</option>
						{strategyVersion > 0 && !availableVersions.some((entry) => entry.version === strategyVersion) ? (
							<option value={strategyVersion}>v{strategyVersion}</option>
						) : null}
						{availableVersions.map((entry) => (
							<option key={entry.version} value={entry.version}>
								v{entry.version} · {entry.lifecycleState}
							</option>
						))}
					</select>
				</label>
				{!initialStrategyId && !strategies.isLoading && !strategies.error && published.length === 0 ? (
					<p>尚无已发布策略，请先在策略目录完成发布。</p>
				) : null}
				<label className="block">
					开始日期
					<input
						type="date"
						className={fieldClass}
						value={startDate}
						max={endDate || undefined}
						onChange={(event) => setStartDate(event.currentTarget.value)}
						required
					/>
				</label>
				<label className="block">
					结束日期
					<input
						type="date"
						className={fieldClass}
						value={endDate}
						min={startDate || undefined}
						aria-describedby={checkCoverage ? "backtest-end-date-coverage" : undefined}
						aria-invalid={endOutsideCoverage || undefined}
						onChange={(event) => setEndDate(event.currentTarget.value)}
						required
					/>
				</label>
				{confirmation ? (
					<div className="space-y-1 text-xs" role="status">
						<p>
							已确认缩窗 {confirmation.startDate} 至 {confirmation.endDate}。原请求日期随运行保存。
						</p>
						<p className="break-all">固定版本 {confirmation.dataVersionId}</p>
						{!key && (
							<button type="button" className="underline" onClick={() => setConfirmedWindow(null)}>
								撤销确认
							</button>
						)}
					</div>
				) : null}
				{checkCoverage && !confirmation ? (
					<div id="backtest-end-date-coverage" className="text-xs text-(--color-foreground-secondary)">
						{coveragePending ? <p role="status">正在核对规范数据覆盖范围…</p> : null}
						{coverageEnd ? (
							<p>
								{dataVersionId ? "所选" : candidateOnly ? "候选" : "当前"}规范数据覆盖至 {coverageEnd}。
							</p>
						) : null}
						{coverage ? (
							<>
								<p>{releaseName}</p>
								{coverage.effective_start_date && coverage.effective_end_date ? (
									<p>
										开市区间 {coverage.effective_start_date} 至 {coverage.effective_end_date}。
									</p>
								) : null}
								{coverage.preview_only && coverage.eligible && !endOutsideCoverage ? (
									<p>可提交验证。提交时将核验所选版本的行情和策略所需数据。</p>
								) : null}
								{!coverage.preview_only && fullCheckCurrent && coverage.eligible && !endOutsideCoverage ? (
									<p>完整预检通过。</p>
								) : null}
								<details>
									<summary>版本详情</summary>
									<p className="break-all">
										范围 {coverage.scope_key ?? "未记录"} · 版本 {coverage.data_version_id}
									</p>
								</details>
								{financialDecision ? (
									<p>
										{financialDecision.decision_date} 名册 {financialDecision.candidate_count} · 财务共同覆盖{" "}
										{financialDecision.common_count}/
										{financialDecision.eligible_candidate_count ?? financialDecision.candidate_count} · 信息截止{" "}
										{financialDecision.knowledge_cutoff} · 分母为可参与标的
									</p>
								) : null}
								{coverage.start_date || coverage.warmup_sessions != null ? (
									<p>
										{coverage.start_date ? `价格与执行覆盖起点 ${coverage.start_date}` : "该版本暂无合格起点"}
										{coverage.warmup_sessions != null ? ` · 预热需 ${coverage.warmup_sessions} 个交易日` : ""}。
									</p>
								) : null}
								{!coverage.preview_only && coverage.eligible && !fullCheckCurrent ? (
									<p>已核验该 ETF 版本的日期、预热、行情与执行输入。</p>
								) : null}
								{coverage.rebalance_freq && (
									<p>
										实际调仓频率 {coverage.rebalance_freq}
										{coverage.decision_dates?.length ? ` · ${coverage.decision_dates.length} 个计划决策日` : ""}
									</p>
								)}
								{coverage.limitations?.map((limitation) => (
									<p key={limitation}>{limitation}</p>
								))}
								{coverage.reason ? (
									<p role="alert" className="text-(--color-led-danger)">
										{coverage.reason}
									</p>
								) : null}
								{suggestion && (
									<div className="mt-2 space-y-1 border-t border-(--color-border-subtle) pt-2">
										<p>
											已完整预检 {suggestion.start_date} 至 {suggestion.end_date} · 版本{" "}
											{coverage.data_version_id.slice(0, 8)}
										</p>
										<p>舍弃 {suggestion.discarded_sessions.length} 个原请求开市日。本次不计算这些日期的收益与成交。</p>
										<details>
											<summary className="cursor-pointer underline">查看舍弃日期</summary>
											<p>{suggestion.discarded_sessions.join("、")}</p>
										</details>
										<Button
											type="button"
											size="sm"
											variant="outline"
											onClick={() =>
												setConfirmedWindow({
													startDate: suggestion.start_date,
													endDate: suggestion.end_date,
													dataVersionId: coverage.data_version_id,
													originalFingerprint,
												})
											}
										>
											确认使用此区间
										</Button>
									</div>
								)}
								{coverage.alternatives?.map((option) => (
									<button
										key={option.data_version_id}
										type="button"
										className="block break-all text-left underline"
										onClick={() => setDataVersionId(option.data_version_id)}
									>
										选择版本 {releaseName}（{option.start_date} 至 {option.end_date}，
										{option.data_version_id.slice(0, 8)}）
									</button>
								))}
							</>
						) : null}
						{endOutsideCoverage && !coverage?.reason ? (
							<p role="alert" className="text-(--color-led-danger)">
								结束日期不能晚于 {coverageEnd}。
							</p>
						) : null}
						{!coveragePending && coverageQuery.isError ? (
							<>
								<p>暂无法核对规范数据覆盖范围。</p>
								<p role="alert" className="text-(--color-led-danger)">
									{describeApiError(coverageQuery.error)}
								</p>
								{dataVersionId ? (
									<button type="button" className="underline" onClick={() => setDataVersionId("")}>
										查看该范围的当前版本
									</button>
								) : null}
							</>
						) : null}
						{fullCheckCurrent && fullCheck.isError ? (
							<p role="alert">完整预检失败。{describeApiError(fullCheck.error)}</p>
						) : null}
						{fullInput ? (
							<button
								type="button"
								className="mr-3 underline disabled:opacity-50"
								disabled={fullCheckCurrent && fullCheck.isPending}
								onClick={() => {
									setConfirmedWindow(null);
									fullCheck.mutate(fullInput);
								}}
							>
								{fullCheckCurrent && fullCheck.isPending ? "正在完整预检…" : "完整预检"}
							</button>
						) : null}
						<button
							type="button"
							className="underline disabled:opacity-50"
							disabled={coveragePending}
							onClick={() => {
								setConfirmedWindow(null);
								fullCheck.reset();
								void coverageQuery.refetch();
							}}
						>
							重新核对覆盖范围
						</button>
					</div>
				) : null}
				<label className="block">
					规范数据版本（选填）
					<input
						className={fieldClass}
						value={dataVersionId}
						onChange={(event) => setDataVersionId(event.currentTarget.value.trim())}
						pattern={DATA_VERSION_ID_HTML_PATTERN}
						title="64 位小写十六进制或 Lake v2 数据版本（lake-v2:{dataset}:gen-{N}）"
						placeholder="留空使用策略样本池当前发布"
						aria-describedby="backtest-data-version-help"
					/>
				</label>
				<p id="backtest-data-version-help" className="text-xs text-(--color-foreground-secondary)">
					留空使用当前发布。选择上方候选可固定本次提交的版本。
				</p>
				<label className="block">
					初始资金（元）
					<input
						type="number"
						className={fieldClass}
						min="0.01"
						step="0.01"
						value={initialCash}
						onChange={(event) => setInitialCash(event.currentTarget.value)}
						required
					/>
				</label>
				<label className="flex items-center gap-2">
					<input
						type="checkbox"
						checked={allowExperimental}
						onChange={(event) => setAllowExperimental(event.currentTarget.checked)}
					/>
					允许实验数据
				</label>
				<p className="text-xs text-(--color-foreground-secondary)">
					允许实验数据仅对本次研究生效，不代表历史认证或真实交易资格。
				</p>
				<Button
					type="submit"
					disabled={
						!strategyId ||
						strategyVersion <= 0 ||
						coverageBlocked ||
						(!initialStrategyId && (strategies.isError || strategies.isLoading))
					}
				>
					{submit.isPending ? "正在提交…" : "提交回测"}
				</Button>
			</fieldset>
			{storageError ? <p role="alert">{storageError}</p> : null}
			{submit.error ? (
				<p role="alert" className="text-(--color-led-danger)">
					{describeApiError(submit.error)}
				</p>
			) : null}
			{runId ? (
				<p role="status">
					本次回测已创建，状态以运行详情为准。
					<a className="underline" href={`/research/backtests/${encodeURIComponent(runId)}`}>
						查看本次回测
					</a>
				</p>
			) : null}
			{runId ? (
				<Button
					type="button"
					variant="outline"
					onClick={() => {
						if (persist(new URLSearchParams())) submit.reset();
					}}
				>
					开始另一回测
				</Button>
			) : null}
			<p className="text-xs text-(--color-foreground-secondary)">
				失败后输入保留；本标签页刷新或返回后可找回提交。关闭标签页后请从回测列表查找。
			</p>
		</form>
	);
}
