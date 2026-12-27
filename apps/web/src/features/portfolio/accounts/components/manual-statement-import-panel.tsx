import { useState } from "react";
import { ApiError } from "@/api/errors";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import {
	type CsvImportResponse,
	importManualStatement,
	type ManualAccountEvent,
	type ManualStatementImportBody,
	previewManualStatementImport,
	type StatementImportPreviewResponse,
	type StatementParserFormat,
	type StatementPreviewRowResponse,
} from "../../api/manual-accounts";
import { downloadTextBlob } from "../lib/download";
import { toStatementTemplateCsv } from "../lib/statement-import";

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2 py-1.5 font-data text-sm text-(--color-foreground) disabled:opacity-60";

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

const PARSER_FORMAT_LABELS: Readonly<Record<string, string>> = {
	tonghuashun: "同花顺交割单",
	eastmoney: "东方财富交割单",
	huatai: "华泰证券交割单",
	citic: "中信证券交割单",
	cms: "招商证券交割单",
	ditto_csv: "Ditto 标准 CSV",
};

const ROW_STATUS_BADGE: Readonly<
	Record<StatementPreviewRowResponse["status"], { readonly label: string; readonly cls: string }>
> = {
	new: {
		label: "可入账",
		cls: "text-(--color-status-healthy-fg)",
	},
	duplicate: {
		label: "重复指纹（跳过）",
		cls: "text-(--color-risk-warning-fg)",
	},
	conflict: {
		label: "冲突需核对",
		cls: "text-(--color-risk-critical-fg) font-semibold",
	},
	ambiguous_match: {
		label: "疑似重复（待人工确认）",
		cls: "text-(--color-risk-warning-fg) font-semibold",
	},
};

function bytesToBase64(bytes: Uint8Array): string {
	let binary = "";
	const chunkSize = 0x8000;
	for (let offset = 0; offset < bytes.length; offset += chunkSize) {
		const slice = bytes.subarray(offset, offset + chunkSize);
		binary += String.fromCharCode(...slice);
	}
	return btoa(binary);
}

async function readFileAsBase64(file: File): Promise<string> {
	if (typeof file.arrayBuffer === "function") {
		const buffer = await file.arrayBuffer();
		return bytesToBase64(new Uint8Array(buffer));
	}
	return new Promise<string>((resolve, reject) => {
		const reader = new FileReader();
		reader.onload = () => {
			if (reader.result instanceof ArrayBuffer) {
				resolve(bytesToBase64(new Uint8Array(reader.result)));
			} else {
				reject(new Error("无法读取二进制文件内容"));
			}
		};
		reader.onerror = () => reject(reader.error ?? new Error("文件读取失败"));
		reader.readAsArrayBuffer(file);
	});
}

interface ActivePayload {
	readonly body: ManualStatementImportBody;
	readonly sourceLabel: string;
}

/**
 * 可插拔对账单 / 同花顺交割单预览与导入（Stage N4D）：
 * 支持格式选择（自动识别 / 同花顺交割单 / Ditto 标准 CSV）、合并同委托分拆成交、
 * GBK/UTF-8 原始字节 base64 无损上传、服务端干跑预览（业务分类、重复指纹、现金影响与告警）
 * 及一键幂等入账。
 */
export function ManualStatementImportPanel({
	accountId,
	events: _events,
	onImported,
}: {
	readonly accountId: string;
	readonly events: readonly ManualAccountEvent[];
	readonly onImported: () => Promise<void> | void;
}) {
	const [parserFormat, setParserFormat] = useState<StatementParserFormat>("auto");
	const [mergeSameOrder, setMergeSameOrder] = useState<boolean>(true);
	const [file, setFile] = useState<File | null>(null);
	const [pasted, setPasted] = useState("");
	const [activePayload, setActivePayload] = useState<ActivePayload | null>(null);
	const [preview, setPreview] = useState<StatementImportPreviewResponse | null>(null);
	const [outcome, setOutcome] = useState<CsvImportResponse | null>(null);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);

	async function startPreview(): Promise<void> {
		setBusy(true);
		setError(null);
		setOutcome(null);
		try {
			let body: ManualStatementImportBody;
			let sourceLabel: string;
			if (file !== null) {
				const contentBase64 = await readFileAsBase64(file);
				body = {
					content_base64: contentBase64,
					csv_text: null,
					parser_format: parserFormat,
					merge_same_order: mergeSameOrder,
				};
				sourceLabel = file.name;
			} else {
				body = {
					csv_text: pasted,
					content_base64: null,
					parser_format: parserFormat,
					merge_same_order: mergeSameOrder,
				};
				sourceLabel = "粘贴内容";
			}
			const result = await previewManualStatementImport(accountId, body);
			if (result.account_id !== accountId || !result.ledger_hash) throw new Error("交割单预览与当前账户不匹配，请重试");
			setActivePayload({ body: { ...body, expected_ledger_hash: result.ledger_hash }, sourceLabel });
			setPreview(result);
		} catch (cause) {
			setPreview(null);
			setActivePayload(null);
			setError(cause instanceof Error ? cause.message : "预览解析失败");
		} finally {
			setBusy(false);
		}
	}

	async function confirmImport(): Promise<void> {
		if (busy || outcome || !preview || !activePayload || preview.can_commit !== true) return;
		setBusy(true);
		setError(null);
		try {
			const result = await importManualStatement(accountId, activePayload.body);
			if (result.account_id !== accountId) throw new Error("交割单回执账户不符，请核对账本");
			setOutcome(result);
			if (result.failed_count === 0) await onImported();
		} catch (cause) {
			if (cause instanceof ApiError && cause.status === 409) {
				setPreview(null);
				setActivePayload(null);
				setError("账本已更新，请核对原输入并重新解析预览");
			} else setError(cause instanceof Error ? cause.message : "确认入账失败");
		} finally {
			setBusy(false);
		}
	}

	function resetToInput(): void {
		setFile(null);
		setPasted("");
		setActivePayload(null);
		setPreview(null);
		setOutcome(null);
		setError(null);
	}

	return (
		<section
			aria-label="对账单流水导入"
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)"
		>
			<header className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) px-4 py-3">
				<div>
					<h2 className="text-sm font-semibold text-(--color-foreground)">对账单流水导入</h2>
					<p className="mt-1 text-xs text-(--color-foreground-tertiary)">
						支持真二进制 Excel（.xlsx / .xls）与五大券商模板（华泰 / 中信 / 招商 / 同花顺 / 东方财富）及 Ditto 标准
						CSV，自动归类 GC001 逆回购、可转债与新股中签；先干跑预览核对业务指纹，确认后幂等入账。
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
					<div className="flex flex-wrap items-center gap-4 text-xs">
						<label className="flex items-center gap-2 text-(--color-foreground-secondary)">
							交割单格式
							<select
								aria-label="交割单格式"
								data-testid="statement-parser-format"
								value={parserFormat}
								disabled={busy}
								onChange={(event) => setParserFormat(event.currentTarget.value as StatementParserFormat)}
								className={INPUT_CLASS}
							>
								<option value="auto">自动识别（华泰 / 中信 / 招商 / 同花顺 / 东财 / Ditto CSV）</option>
								<option value="tonghuashun">同花顺交割单</option>
								<option value="eastmoney">东方财富交割单</option>
								<option value="huatai">华泰证券交割单</option>
								<option value="citic">中信证券交割单</option>
								<option value="cms">招商证券交割单</option>
								<option value="ditto_csv">Ditto 标准 CSV</option>
							</select>
						</label>
						<DittoCheckbox
							ariaLabel="合并同委托分拆成交"
							testId="statement-merge-same-order"
							checked={mergeSameOrder}
							disabled={busy}
							onCheckedChange={setMergeSameOrder}
							label="合并同委托分拆成交"
						/>
					</div>

					<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
						选择对账单 CSV / Excel 文件
						<input
							aria-label="选择对账单 CSV 文件"
							disabled={busy}
							type="file"
							key={file ? "selected" : "empty"}
							accept=".xlsx,.xls,.csv,.tsv,.txt,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/vnd.ms-excel,text/csv,text/tab-separated-values,text/plain"
							className="font-data text-xs text-(--color-foreground-secondary)"
							onChange={(event) => {
								const next = event.currentTarget.files?.[0] ?? null;
								setFile(next);
								if (next) setPasted("");
							}}
						/>
						<span className="text-(--color-foreground-tertiary)">
							{file && <strong>本次使用文件 {file.name}。粘贴文本将取消选择。</strong>}文件将以原始字节 Base64
							无损传输，原生支持二进制 .xlsx / .xls 工作簿与 GBK / GB18030 / UTF-8 编码。
						</span>
					</label>

					<label className="flex flex-col gap-1 text-xs text-(--color-foreground-secondary)">
						或粘贴 CSV 内容
						<textarea
							aria-label="或粘贴 CSV 内容"
							disabled={busy}
							className={`${INPUT_CLASS} min-h-24 resize-y font-sans`}
							placeholder="支持粘贴 Ditto 标准 CSV 或同花顺制表符交割单文本…"
							value={pasted}
							onChange={(event) => {
								setFile(null);
								setPasted(event.currentTarget.value);
							}}
						/>
					</label>

					<div className="flex items-center gap-3">
						<Button
							type="button"
							disabled={busy || (file === null && pasted.trim() === "")}
							onClick={() => void startPreview()}
						>
							{busy ? "解析预览中…" : "解析预览"}
						</Button>
						<span className="text-xs text-(--color-foreground-tertiary)">
							预览为干跑校验，不改动账本；确认入账前可核对每条业务类别与幂等指纹。
						</span>
					</div>
				</div>
			) : (
				<div data-testid="statement-import-preview" className="grid gap-3 p-4">
					<div
						role="status"
						className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-3 py-2 text-xs text-(--color-foreground-secondary)"
					>
						<div className="flex flex-wrap items-center gap-2">
							<span className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-1.5 py-0.5 font-medium text-(--color-foreground)">
								{PARSER_FORMAT_LABELS[preview.broker_template ?? preview.parser_format_used] ??
									preview.parser_format_used}
							</span>
							<span className="font-data">编码 {preview.detected_encoding}</span>
							{preview.merged_order_groups > 0 && (
								<span className="rounded-(--radius-sm) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1.5 py-0.5 text-(--brand-accent-stamp-fg)">
									合并同委托 {preview.merged_order_groups} 组
								</span>
							)}
							<span>
								共 {preview.total_rows} 行：{preview.new_count} 条可入账 · {preview.duplicate_count} 条重复指纹 ·{" "}
								{preview.conflict_count} 条冲突 · {preview.failed_count} 条解析错误
								{activePayload ? `（来源：${activePayload.sourceLabel}）` : ""}
							</span>
						</div>
						<span className="font-data tabular-nums text-(--color-foreground)">
							可用现金：¥{money(preview.before_cash_available)} → ¥{money(preview.after_cash_available)}（
							{money(preview.cash_delta)}）
						</span>
					</div>

					{preview.warnings.length > 0 && (
						<div
							data-testid="statement-import-warnings"
							role="status"
							className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-risk-warning-bg) px-3 py-2 text-xs text-(--color-risk-warning-fg)"
						>
							<p className="font-medium">导入预览提示：</p>
							<ul className="mt-1 list-inside list-disc space-y-0.5">
								{preview.warnings.map((warning) => (
									<li key={warning}>{warning}</li>
								))}
							</ul>
						</div>
					)}

					{preview.errors.length > 0 && (
						<div
							data-testid="statement-import-errors"
							role="alert"
							className="rounded-(--radius-sm) border border-(--color-risk-critical-fg)/40 bg-(--color-risk-critical-bg) px-3 py-2 text-xs text-(--color-risk-critical-fg)"
						>
							<p className="font-medium">解析失败行（{preview.errors.length} 条）：</p>
							<ul className="mt-1 list-inside list-disc space-y-0.5 font-data">
								{preview.errors.map((err) => (
									<li key={`${err.row_number}-${err.reason}`}>
										第 {err.row_number} 行：{err.reason}
									</li>
								))}
							</ul>
						</div>
					)}

					<DittoTable
						tableId="manual-statement-import-preview"
						caption="对账单导入预览"
						tableAriaLabel="对账单导入预览"
						rows={preview.items}
						columns={
							[
								{
									id: "rows",
									header: "源行号",
									sticky: true,
									alwaysVisible: true,
									render: (row) => <span className="font-data">{row.row_numbers.join(",")}</span>,
								},
								{
									id: "category",
									header: "业务类别",
									alwaysVisible: true,
									render: (row) => (
										<div className="flex flex-col">
											<span className="font-semibold text-(--color-foreground)">
												{EVENT_LABELS[row.event_type] ?? row.event_type}
											</span>
											{row.raw_operation && row.raw_operation !== row.event_type && (
												<span className="text-xs text-(--color-foreground-tertiary)">{row.raw_operation}</span>
											)}
										</div>
									),
								},
								{
									id: "security",
									header: "标的",
									render: (row) => (
										<div className="flex flex-col">
											<span className="font-data text-(--color-foreground)">
												{row.raw_symbol ?? (row.instrument_id !== null ? `#${row.instrument_id}` : "—")}
											</span>
											{row.raw_security_name && (
												<span className="text-xs text-(--color-foreground-secondary)">{row.raw_security_name}</span>
											)}
										</div>
									),
								},
								{
									id: "date",
									header: "日期 / 时间",
									render: (row) => (
										<span className="font-data">
											{row.trade_date}
											{row.executed_at ? ` ${row.executed_at}` : ""}
										</span>
									),
								},
								{
									id: "quantity",
									header: "数量",
									numeric: true,
									render: (row) => (
										<span className="inline-flex items-center gap-1 font-data tabular-nums">
											<span>{row.quantity}</span>
											{row.merged_fill_count > 1 && (
												<span className="rounded-(--radius-sm) border border-(--brand-accent)/40 bg-(--brand-accent-subtle) px-1 text-xs text-(--brand-accent-stamp-fg)">
													合并 {row.merged_fill_count} 笔
												</span>
											)}
										</span>
									),
								},
								{
									id: "gross",
									header: "均价 / 总额",
									numeric: true,
									render: (row) => (
										<span className="font-data tabular-nums">
											{money(row.price)} / {money(row.gross_amount)}
										</span>
									),
								},
								{
									id: "fees",
									header: "费用 / 税费",
									numeric: true,
									render: (row) => (
										<span className="font-data tabular-nums">
											{money(row.fees)} / {money(row.tax)}
										</span>
									),
								},
								{
									id: "fingerprint",
									header: "幂等指纹与状态",
									alwaysVisible: true,
									render: (row) => {
										const badge = ROW_STATUS_BADGE[row.status] ?? ROW_STATUS_BADGE.new;
										const isCutoffSkipped =
											row.status === "duplicate" && row.warnings.some((w) => w.includes("期初") || w.includes("截止"));
										const needsRowResolution =
											row.status === "conflict" ||
											row.warnings.some((w) => w.includes("费用") || w.includes("歧义") || w.includes("唯一"));
										return (
											<div className="flex flex-col gap-0.5">
												<span className={badge.cls}>{isCutoffSkipped ? "期初截止前已反映 · 跳过" : badge.label}</span>
												<span
													className="max-w-44 truncate font-data text-xs text-(--color-foreground-tertiary)"
													title={row.business_fingerprint}
												>
													{row.business_fingerprint}
												</span>
												{row.warnings.length > 0 && (
													<span className="text-xs text-(--color-risk-warning-fg)">{row.warnings.join("；")}</span>
												)}
												{needsRowResolution && (
													<span
														data-testid={`statement-row-resolution-${row.row_numbers.join("-")}`}
														className="text-xs font-medium text-(--text-link)"
													>
														需人工逐行核对（请在右侧账本流水表单录入更正或补充外部成交标识）
													</span>
												)}
											</div>
										);
									},
								},
							] satisfies readonly DittoTableColumn<StatementPreviewRowResponse>[]
						}
						getRowKey={(row) => `${row.idempotency_key}-${row.row_numbers.join("-")}`}
						getRowClassName={(row) =>
							row.status === "conflict"
								? "bg-(--color-risk-critical-bg)"
								: row.status === "duplicate"
									? "bg-(--color-risk-warning-bg)"
									: undefined
						}
						showPresetBar={false}
						emptyMessage="预览中暂无可识别的业务流水行。"
					/>

					<div className="flex flex-wrap items-center gap-3">
						<Button
							type="button"
							data-testid="statement-confirm-import-btn"
							disabled={busy || outcome !== null || preview.can_commit !== true || preview.items.length === 0}
							onClick={() => void confirmImport()}
						>
							{busy
								? "入账中…"
								: preview.new_count > 0
									? `确认入账（${preview.new_count} 条新增）`
									: `确认入账（${preview.items.length} 条幂等核对）`}
						</Button>
						<Button type="button" variant="outline" disabled={busy} onClick={resetToInput}>
							重新选择文件
						</Button>
						{preview.can_commit !== true && (
							<span role="alert" className="text-xs text-(--color-risk-critical-fg)">
								存在冲突或阻断性错误，暂不可提交入账，请先修正源文件后重新预览。
							</span>
						)}
					</div>
				</div>
			)}

			{outcome !== null && (
				<div
					role="status"
					className="border-t border-(--color-border-subtle) bg-(--color-surface-strip) px-4 py-3 text-xs text-(--color-foreground-secondary)"
				>
					<p>
						导入完成：新入账 {outcome.imported_count} 条、重放 {outcome.replayed_count} 条
						{outcome.failed_count > 0 ? `、失败 ${outcome.failed_count} 条` : ""}（
						{PARSER_FORMAT_LABELS[outcome.broker_template ?? outcome.parser_format_used] ?? outcome.parser_format_used}{" "}
						· {outcome.detected_encoding}
						{outcome.merged_order_groups > 0 ? ` · 合并同委托 ${outcome.merged_order_groups} 组` : ""}）。
					</p>
					{outcome.warnings && outcome.warnings.length > 0 && (
						<ul className="mt-1 list-inside list-disc text-(--color-risk-warning-fg)">
							{outcome.warnings.map((warning) => (
								<li key={warning}>{warning}</li>
							))}
						</ul>
					)}
					{outcome.errors.length > 0 && (
						<ul className="mt-1 list-inside list-disc text-(--color-risk-critical-fg)">
							{outcome.errors.map((err) => (
								<li key={`${err.row_number}-${err.reason}`}>
									第 {err.row_number} 行：{err.reason}
								</li>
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
