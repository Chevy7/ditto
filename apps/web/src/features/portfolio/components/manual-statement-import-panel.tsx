import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { type ManualAccountEvent, type ManualEventBody, recordManualAccountEvent } from "../api/manual-accounts";
import { downloadTextBlob } from "../lib/download";
import {
	type DuplicateSource,
	findDuplicateRows,
	hashStatementContent,
	type ImportRow,
	importIdempotencyKey,
	importRowToEventBody,
	parseStatementCsv,
	toStatementTemplateCsv,
} from "../lib/statement-import";

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1.5 font-data text-sm text-(--color-foreground) disabled:opacity-60";

// 展示层千分位（票 772 视觉门）：与账本/快照同 Intl 口径；非数字原样显示。
const money = (value: string): string => {
	const parsed = Number(value);
	if (value.trim() === "" || !Number.isFinite(parsed)) return value;
	return new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(parsed);
};

const EVENT_LABELS: Readonly<Record<string, string>> = {
	opening_cash: "期初现金",
	opening_position: "期初持仓",
	buy: "买入",
	sell: "卖出",
	deposit: "资金存入",
	withdrawal: "资金取出",
	fee: "费用",
	tax: "税费",
	interest: "利息",
	dividend: "分红",
	transfer_in: "证券转入",
	transfer_out: "证券转出",
	split: "拆分",
	merge: "合并",
	other_corporate_action: "其他公司行动",
};

interface ImportOutcome {
	readonly created: number;
	readonly replayed: number;
	readonly failures: readonly string[];
}

interface PreviewState {
	readonly fileHash: string;
	readonly rows: readonly ImportRow[];
	readonly duplicates: ReadonlyMap<number, DuplicateSource>;
	readonly truncated: boolean;
}

/**
 * 对账单流水导入（票 772）：上传/粘贴 → 预览（逐行校验 + 疑似重复标记）→
 * 确认入账。解析与重复检测都在本地完成（解析不是财务重算，账本事件由工作面
 * 提供）；确认逐行复用现有 record-event 端点，幂等键 import:<文件哈希>:<行序>
 * 由文件内容派生——同一文件重复确认=服务端精确重放，零双记。
 */
export function ManualStatementImportPanel({
	accountId,
	events,
	onImported,
}: {
	readonly accountId: string;
	/** 当前账本事件：预览时用于「疑似重复」检测（同类型+同日+同额+同 instrument）。 */
	readonly events: readonly ManualAccountEvent[];
	/** 入账完成后由工作面重读账本（导入的事件与重复标记立即回到同一事实源）。 */
	readonly onImported: () => Promise<void> | void;
}) {
	const [file, setFile] = useState<File | null>(null);
	const [pasted, setPasted] = useState("");
	const [preview, setPreview] = useState<PreviewState | null>(null);
	const [excluded, setExcluded] = useState<ReadonlySet<number>>(() => new Set());
	const [outcome, setOutcome] = useState<ImportOutcome | null>(null);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);

	const summary = useMemo(() => {
		if (preview === null) return null;
		let valid = 0;
		let invalid = 0;
		for (const row of preview.rows) {
			if (row.kind === "valid") valid += 1;
			else invalid += 1;
		}
		return { valid, invalid, duplicates: preview.duplicates.size };
	}, [preview]);

	async function startPreview(): Promise<void> {
		setError(null);
		setOutcome(null);
		try {
			const text = file !== null ? await file.text() : pasted;
			const fileHash = await hashStatementContent(text);
			const parsed = parseStatementCsv(text);
			setPreview({
				fileHash,
				rows: parsed.rows,
				duplicates: findDuplicateRows(parsed.rows, events),
				truncated: parsed.truncated,
			});
			setExcluded(new Set());
		} catch (cause) {
			setPreview(null);
			setError(cause instanceof Error ? cause.message : "解析失败");
		}
	}

	async function confirmImport(): Promise<void> {
		if (preview === null) return;
		const rows = preview.rows.filter(
			(row): row is Extract<ImportRow, { kind: "valid" }> => row.kind === "valid" && !excluded.has(row.rowIndex),
		);
		if (rows.length === 0) return;
		setBusy(true);
		setError(null);
		let created = 0;
		let replayed = 0;
		const failures: string[] = [];
		// 逐行顺序提交：每行独立幂等键，单行失败不吞掉其余行，失败原因按行汇报。
		for (const row of rows) {
			const body: ManualEventBody = importRowToEventBody(row, importIdempotencyKey(preview.fileHash, row.rowIndex));
			try {
				const receipt = await recordManualAccountEvent(accountId, body);
				if (receipt.status === "replayed") replayed += 1;
				else created += 1;
			} catch (cause) {
				failures.push(
					`第 ${row.lineNumber} 行（${EVENT_LABELS[row.eventType] ?? row.eventType}）：${cause instanceof Error ? cause.message : String(cause)}`,
				);
			}
		}
		setOutcome({ created, replayed, failures });
		setBusy(false);
		await onImported();
	}

	function resetToInput(): void {
		setFile(null);
		setPasted("");
		setPreview(null);
		setExcluded(new Set());
		setOutcome(null);
		setError(null);
	}

	const includedValidRows =
		preview?.rows.filter(
			(row): row is Extract<ImportRow, { kind: "valid" }> => row.kind === "valid" && !excluded.has(row.rowIndex),
		) ?? [];

	return (
		<section
			aria-label="对账单流水导入"
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)"
		>
			<header className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) px-4 py-3">
				<div>
					<h2 className="text-sm font-semibold text-(--color-foreground)">对账单流水导入</h2>
					<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
						CSV 一行一条事件；先预览逐行核对，确认后才入账。同一文件重复确认会精确重放，不会重复入账。
					</p>
				</div>
				<Button
					type="button"
					variant="outline"
					size="sm"
					onClick={() => downloadTextBlob(toStatementTemplateCsv(), "ditto-statement-template.csv")}
				>
					下载模板 CSV
				</Button>
			</header>

			{preview === null ? (
				<div className="grid gap-3 p-4">
					<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
						选择对账单 CSV 文件
						<input
							aria-label="选择对账单 CSV 文件"
							type="file"
							accept=".csv,text/csv"
							className="font-data text-xs text-(--color-foreground-secondary)"
							onChange={(event) => setFile(event.currentTarget.files?.[0] ?? null)}
						/>
					</label>
					<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
						或粘贴 CSV 内容
						<textarea
							aria-label="或粘贴 CSV 内容"
							className={`${INPUT_CLASS} min-h-24 resize-y font-sans`}
							placeholder="event_type,trade_date,…"
							value={pasted}
							onChange={(event) => setPasted(event.currentTarget.value)}
						/>
					</label>
					<div className="flex items-center gap-3">
						<Button
							type="button"
							disabled={busy || (file === null && pasted.trim() === "")}
							onClick={() => void startPreview()}
						>
							解析预览
						</Button>
						<span className="text-[11px] text-(--color-foreground-tertiary)">
							解析在本地完成；文件内容不会自动入账。
						</span>
					</div>
				</div>
			) : (
				<div className="grid gap-3 p-4">
					<p role="status" className="text-xs text-(--color-foreground-secondary)">
						共 {preview.rows.length} 行：{summary?.valid ?? 0} 行可入账
						{summary && summary.duplicates > 0 ? `（其中 ${summary.duplicates} 行疑似重复）` : ""}、
						{summary?.invalid ?? 0} 行解析错误
						{file !== null ? `（来源：${file.name}）` : "（来源：粘贴内容）"}
					</p>
					{preview.truncated && (
						<p
							role="alert"
							className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-risk-warning-bg) px-3 py-2 text-xs text-(--color-risk-warning-fg)"
						>
							存在未闭合引号：错误行之后的剩余内容未解析，修复后重新预览。
						</p>
					)}
					<div className="overflow-x-auto">
						<table className="w-full min-w-[720px] text-left text-xs">
							<thead className="bg-(--color-surface-strip) text-(--color-foreground-tertiary)">
								<tr>
									<th scope="col" className="px-2 py-2 font-medium">
										入账
									</th>
									<th scope="col" className="px-2 py-2 font-medium">
										行
									</th>
									<th scope="col" className="px-2 py-2 font-medium">
										类型
									</th>
									<th scope="col" className="px-2 py-2 font-medium">
										日期
									</th>
									<th scope="col" className="px-2 py-2 font-medium">
										总额
									</th>
									<th scope="col" className="px-2 py-2 font-medium">
										费用 / 税费
									</th>
									<th scope="col" className="px-2 py-2 font-medium">
										数量
									</th>
									<th scope="col" className="px-2 py-2 font-medium">
										Instrument
									</th>
									<th scope="col" className="px-2 py-2 font-medium">
										状态
									</th>
								</tr>
							</thead>
							<tbody>
								{preview.rows.map((row) => {
									const duplicate = row.kind === "valid" ? preview.duplicates.get(row.rowIndex) : undefined;
									return (
										<tr
											key={row.rowIndex}
											className={`border-t border-(--color-border-subtle) ${row.kind === "error" ? "bg-(--color-risk-warning-bg) text-(--color-risk-warning-fg)" : "text-(--color-foreground)"}`}
										>
											<td className="px-2 py-2">
												{row.kind === "valid" ? (
													<input
														aria-label={`排除第 ${row.lineNumber} 行`}
														type="checkbox"
														checked={!excluded.has(row.rowIndex)}
														onChange={(event) => {
															const next = new Set(excluded);
															if (event.currentTarget.checked) next.delete(row.rowIndex);
															else next.add(row.rowIndex);
															setExcluded(next);
														}}
													/>
												) : (
													<span aria-hidden="true">—</span>
												)}
											</td>
											<td className="px-2 py-2 font-data">{row.lineNumber}</td>
											{row.kind === "valid" ? (
												<>
													<td className="px-2 py-2 font-semibold">{EVENT_LABELS[row.eventType] ?? row.eventType}</td>
													<td className="px-2 py-2 font-data">{row.tradeDate}</td>
													<td className="px-2 py-2 text-right font-data tabular-nums">
														{money(row.grossAmount)}
													</td>
													<td className="px-2 py-2 text-right font-data tabular-nums">
														{money(row.fees)} / {money(row.tax)}
													</td>
													<td className="px-2 py-2 text-right font-data tabular-nums">{row.quantity}</td>
													<td className="px-2 py-2 font-data">{row.instrumentId === null ? "—" : row.instrumentId}</td>
													<td className="px-2 py-2">
														{duplicate === undefined ? (
															<span className="text-(--color-status-healthy-fg)">可入账</span>
														) : (
															<span className="text-(--color-risk-warning-fg)">
																疑似重复（{duplicate === "ledger" ? "与账本已有事件一致" : "与文件内更早一行一致"}）
															</span>
														)}
													</td>
												</>
											) : (
												<td colSpan={7} className="px-2 py-2">
													解析失败：{row.message}
												</td>
											)}
										</tr>
									);
								})}
							</tbody>
						</table>
					</div>
					<div className="flex flex-wrap items-center gap-3">
						<Button
							type="button"
							disabled={busy || includedValidRows.length === 0}
							onClick={() => void confirmImport()}
						>
							{busy ? "入账中…" : `确认入账（${includedValidRows.length} 行）`}
						</Button>
						<Button type="button" variant="outline" disabled={busy} onClick={resetToInput}>
							重新选择文件
						</Button>
						<span className="text-[11px] text-(--color-foreground-tertiary)">
							取消勾选即排除该行；解析错误的行不会提交。幂等键按文件内容派生，同文件重复确认=精确重放。
						</span>
					</div>
				</div>
			)}

			{outcome !== null && (
				<div
					role="status"
					className="border-t border-(--color-border-subtle) bg-(--color-surface-strip) px-4 py-3 text-xs text-(--color-foreground-secondary)"
				>
					<p>
						导入完成：新入账 {outcome.created} 行、重放 {outcome.replayed} 行
						{outcome.failures.length > 0 ? `、失败 ${outcome.failures.length} 行` : ""}。
					</p>
					{outcome.failures.length > 0 && (
						<ul className="mt-1 list-inside list-disc text-(--color-risk-warning-fg)">
							{outcome.failures.map((failure) => (
								<li key={failure}>{failure}</li>
							))}
						</ul>
					)}
					<Button type="button" variant="outline" size="sm" className="mt-2" onClick={resetToInput}>
						再导入一份
					</Button>
				</div>
			)}
			{error !== null && (
				<p
					role="alert"
					className="border-t border-(--color-border-subtle) px-4 py-2 text-xs text-(--color-risk-critical-fg)"
				>
					{error}
				</p>
			)}
		</section>
	);
}
