import { useState } from "react";
import { Button } from "@/components/ui/button";
import { describeApiError } from "@/lib/api-error-text";
import type { AssetClassParam, FactorEvaluateResult } from "../api/factor-lab";
import {
	useCustomFactors,
	useDeleteCustomFactorMutation,
	useDeleteExternalSignalMutation,
	useExternalSignals,
	useRegisterExternalSignalMutation,
	useUpsertCustomFactorMutation,
} from "../hooks/use-factor-lab";
import type { ScratchpadEntry } from "./scratchpad-storage";

export interface FactorOpenResearchPanelProps {
	readonly currentExpression: string;
	readonly assetClass: AssetClassParam;
	readonly evalResult: FactorEvaluateResult | null;
	readonly legacyScratchpad: readonly ScratchpadEntry[];
	readonly onLoadExpression: (expression: string, assetClass: AssetClassParam) => void;
	readonly onInsertSnippet: (snippet: string) => void;
}

export function buildFactorEvaluationCsv(result: FactorEvaluateResult): string {
	const header = ["trade_date", "rank_ic", "rolling_ir"].join(",");
	const rows = result.icSeries.map((pt) =>
		[
			pt.tradeDate,
			pt.ic !== null && Number.isFinite(pt.ic) ? pt.ic.toFixed(6) : "",
			pt.rollingIr !== null && Number.isFinite(pt.rollingIr) ? pt.rollingIr.toFixed(6) : "",
		].join(","),
	);
	return [header, ...rows].join("\n");
}

export function FactorOpenResearchPanel({
	currentExpression,
	assetClass,
	evalResult,
	legacyScratchpad,
	onLoadExpression,
	onInsertSnippet,
}: FactorOpenResearchPanelProps) {
	const customFactorsQuery = useCustomFactors();
	const externalSignalsQuery = useExternalSignals();
	const upsertFactorMutation = useUpsertCustomFactorMutation();
	const deleteFactorMutation = useDeleteCustomFactorMutation();
	const registerSignalMutation = useRegisterExternalSignalMutation();
	const deleteSignalMutation = useDeleteExternalSignalMutation();

	const [factorName, setFactorName] = useState("");
	const [factorCategory, setFactorCategory] = useState("custom");
	const [signalName, setSignalName] = useState("");
	const [signalPath, setSignalPath] = useState("");
	const [signalDesc, setSignalDesc] = useState("");
	const [feedback, setFeedback] = useState<string | null>(null);

	const handleSaveFactor = async () => {
		const trimmedName = factorName.trim();
		const trimmedExpr = currentExpression.trim();
		if (!trimmedName || !trimmedExpr) return;
		setFeedback(null);
		try {
			const saved = await upsertFactorMutation.mutateAsync({
				name: trimmedName,
				expression: trimmedExpr,
				asset_class: assetClass,
				category: factorCategory.trim() || "custom",
				description: "",
				tags: [],
				last_ic: evalResult?.meanRankIc ?? null,
				last_icir: evalResult?.icIr ?? null,
			});
			setFactorName("");
			setFeedback(`已持久化因子「${saved.name}」至 workstation.sqlite`);
		} catch (err) {
			setFeedback(describeApiError(err, "保存自定义因子失败"));
		}
	};

	const handleMigrateLegacy = async () => {
		if (legacyScratchpad.length === 0) return;
		setFeedback(null);
		let imported = 0;
		for (const item of legacyScratchpad.slice(0, 10)) {
			try {
				await upsertFactorMutation.mutateAsync({
					name: `migrated_${item.id.slice(-6)}`,
					expression: item.expression,
					asset_class: item.assetClass,
					category: "migrated",
					description: "",
					tags: [],
					last_ic: item.meanRankIc,
					last_icir: item.icIr,
				});
				imported += 1;
			} catch {
				// Skip invalid or duplicate legacy entries cleanly.
			}
		}
		setFeedback(`已迁移 ${imported} 条历史 Scratchpad 配方至 SQLite 因子库`);
	};

	const handleDeleteFactor = async (factorId: string, name: string) => {
		setFeedback(null);
		try {
			await deleteFactorMutation.mutateAsync(factorId);
			setFeedback(`已删除自定义因子「${name}」`);
		} catch (err) {
			setFeedback(describeApiError(err, "删除自定义因子失败"));
		}
	};

	const handleDeleteSignal = async (name: string) => {
		setFeedback(null);
		try {
			await deleteSignalMutation.mutateAsync(name);
			setFeedback(`已移除外部 Alpha 信号 ext.${name}`);
		} catch (err) {
			setFeedback(describeApiError(err, "移除外部 Alpha 信号失败"));
		}
	};

	const handleRegisterSignal = async () => {
		const name = signalName.trim();
		const filePath = signalPath.trim();
		if (!name || !filePath) return;
		setFeedback(null);
		try {
			const reg = await registerSignalMutation.mutateAsync({
				signal_name: name,
				file_path: filePath,
				asset_class: assetClass,
				description: signalDesc.trim(),
			});
			setSignalName("");
			setSignalPath("");
			setSignalDesc("");
			setFeedback(`已注册外部 Alpha 信号 ext.${reg.signal_name}（${reg.row_count} 行 · ${reg.instrument_count} 标的）`);
		} catch (err) {
			setFeedback(describeApiError(err, "注册外部信号失败"));
		}
	};

	const customFactors = customFactorsQuery.data ?? [];
	const externalSignals = externalSignalsQuery.data ?? [];

	return (
		<section
			data-testid="factor-open-research-panel"
			aria-label="SQLite 持久化因子库与外部 Alpha 信号注册"
			className="grid gap-3 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) p-3 lg:grid-cols-2"
		>
			{/* Left: SQLite Persistent Custom Factor Library */}
			<div className="space-y-2.5">
				<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-1.5">
					<div>
						<h2 className="text-xs font-semibold text-(--text-primary)">SQLite 持久化因子库</h2>
						<p className="text-xs text-(--text-tertiary)">存储于本机 workstation.sqlite（纳入每日 core 热备，RPO=0）</p>
					</div>
					{legacyScratchpad.length > 0 && (
						<Button
							type="button"
							size="xs"
							variant="outline"
							data-testid="factor-library-migrate-btn"
							disabled={upsertFactorMutation.isPending}
							onClick={() => void handleMigrateLegacy()}
						>
							迁移旧 Scratchpad ({legacyScratchpad.length})
						</Button>
					)}
				</div>

				<div className="flex flex-wrap items-center gap-1.5">
					<input
						type="text"
						aria-label="自定义因子名称"
						data-testid="factor-library-name-input"
						value={factorName}
						onChange={(e) => setFactorName(e.currentTarget.value)}
						placeholder="因子名称（如 rev_20d_clean）"
						className="h-7 min-w-44 flex-1 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-strip) px-2 text-xs text-(--text-primary)"
					/>
					<input
						type="text"
						aria-label="因子分类"
						value={factorCategory}
						onChange={(e) => setFactorCategory(e.currentTarget.value)}
						placeholder="分类"
						className="h-7 w-24 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-strip) px-2 text-xs text-(--text-primary)"
					/>
					<Button
						type="button"
						size="xs"
						variant="default"
						data-testid="factor-library-save-btn"
						disabled={!factorName.trim() || !currentExpression.trim() || upsertFactorMutation.isPending}
						onClick={() => void handleSaveFactor()}
					>
						保存当前公式
					</Button>
				</div>

				{customFactors.length === 0 ? (
					<p className="text-xs text-(--text-tertiary)">暂无已保存的 SQLite 自定义因子。</p>
				) : (
					<ul className="max-h-44 space-y-1 overflow-y-auto" data-testid="factor-library-list">
						{customFactors.map((item) => (
							<li
								key={item.factor_id}
								className="flex items-center justify-between gap-2 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-strip) px-2 py-1 text-xs"
							>
								<div className="min-w-0">
									<div className="flex items-center gap-1.5">
										<span className="truncate font-medium text-(--text-primary)">{item.name}</span>
										<span className="font-data text-(--text-tertiary)">[{item.category}]</span>
										{item.last_ic != null && (
											<span className="font-data tabular-nums text-(--text-secondary)">
												IC {item.last_ic.toFixed(3)}
											</span>
										)}
									</div>
									<p className="truncate font-data text-(--text-tertiary)">{item.expression}</p>
								</div>
								<div className="flex shrink-0 items-center gap-1">
									<Button
										type="button"
										size="xs"
										variant="outline"
										data-testid={`factor-library-load-${item.factor_id}`}
										onClick={() => onLoadExpression(item.expression, item.asset_class)}
									>
										载入
									</Button>
									<Button
										type="button"
										size="xs"
										variant="ghost"
										data-testid={`factor-library-delete-${item.factor_id}`}
										onClick={() => void handleDeleteFactor(item.factor_id, item.name)}
									>
										删除
									</Button>
								</div>
							</li>
						))}
					</ul>
				)}
			</div>

			{/* Right: External Alpha Signal Protocol (Parquet / CSV) */}
			<div className="space-y-2.5">
				<div className="border-b border-(--border-subtle) pb-1.5">
					<h2 className="text-xs font-semibold text-(--text-primary)">外部 Alpha 信号表协议（ext.&lt;name&gt;）</h2>
					<p className="text-xs text-(--text-tertiary)">
						零重 ML 依赖对接外部 LightGBM/PyTorch Parquet/CSV（强制校验 trade_date, instrument_id, alpha_score 与 PIT
						截断）
					</p>
				</div>

				<div className="grid gap-1.5 sm:grid-cols-2">
					<input
						type="text"
						aria-label="外部信号名称"
						data-testid="ext-signal-name-input"
						value={signalName}
						onChange={(e) => setSignalName(e.currentTarget.value)}
						placeholder="信号名（如 lgbm_alpha_v1）"
						className="h-7 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-strip) px-2 font-data text-xs text-(--text-primary)"
					/>
					<input
						type="text"
						aria-label="信号文件路径"
						data-testid="ext-signal-path-input"
						value={signalPath}
						onChange={(e) => setSignalPath(e.currentTarget.value)}
						placeholder="/path/to/signals.parquet 或 .csv"
						className="h-7 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-strip) px-2 font-data text-xs text-(--text-primary)"
					/>
				</div>
				<div className="flex flex-wrap items-center gap-1.5">
					<input
						type="text"
						aria-label="外部信号备注"
						value={signalDesc}
						onChange={(e) => setSignalDesc(e.currentTarget.value)}
						placeholder="备注（可选，如 5日残差 LightGBM 预测）"
						className="h-7 flex-1 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-strip) px-2 text-xs text-(--text-primary)"
					/>
					<Button
						type="button"
						size="xs"
						variant="default"
						data-testid="ext-signal-register-btn"
						disabled={!signalName.trim() || !signalPath.trim() || registerSignalMutation.isPending}
						onClick={() => void handleRegisterSignal()}
					>
						校验并注册
					</Button>
				</div>

				{externalSignals.length === 0 ? (
					<p className="text-xs text-(--text-tertiary)">
						暂无已注册外部信号。亦可在 Jupyter 中调用{" "}
						<code className="font-data">from ditto_application.research import open_research_client</code>
						（外部信号文件须存放于 <code className="font-data">&lt;state_root&gt;/external_signals</code>{" "}
						用户自管白名单目录）。
					</p>
				) : (
					<ul className="max-h-44 space-y-1 overflow-y-auto" data-testid="ext-signal-list">
						{externalSignals.map((sig) => (
							<li
								key={sig.signal_name}
								className="flex items-center justify-between gap-2 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-strip) px-2 py-1 text-xs"
							>
								<div className="min-w-0">
									<div className="flex flex-wrap items-center gap-1.5 font-data">
										<span className="font-semibold text-(--text-primary)">ext.{sig.signal_name}</span>
										<span className="text-(--text-tertiary)">
											{sig.file_format.toUpperCase()} · {sig.row_count}行 · {sig.instrument_count}标的
										</span>
										{sig.has_available_at && (
											<span className="rounded-(--radius-2) border border-(--border-subtle) px-1 text-(--text-secondary)">
												PIT available_at
											</span>
										)}
									</div>
									<p className="truncate font-data text-(--text-tertiary)">
										{sig.min_trade_date ?? "—"} ~ {sig.max_trade_date ?? "—"} · {sig.storage_path}
									</p>
								</div>
								<div className="flex shrink-0 items-center gap-1">
									<Button
										type="button"
										size="xs"
										variant="outline"
										data-testid={`ext-signal-insert-${sig.signal_name}`}
										onClick={() => onInsertSnippet(`cs_zscore(ext.${sig.signal_name})`)}
									>
										插入 DSL
									</Button>
									<Button
										type="button"
										size="xs"
										variant="ghost"
										data-testid={`ext-signal-delete-${sig.signal_name}`}
										onClick={() => void handleDeleteSignal(sig.signal_name)}
									>
										移除
									</Button>
								</div>
							</li>
						))}
					</ul>
				)}
			</div>

			{feedback && (
				<p
					role="status"
					data-testid="factor-open-research-feedback"
					className="text-xs text-(--text-secondary) lg:col-span-2"
				>
					{feedback}
				</p>
			)}
		</section>
	);
}
