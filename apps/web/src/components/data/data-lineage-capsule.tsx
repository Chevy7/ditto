import { DittoIcon } from "@/components/ui/ditto-icon";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

export type SourceAuthorityTier = "statutory_exchange" | "official_macro" | "vendor_modeled";

export interface DataLineageSummaryWire {
	readonly aligned_business_date?: string | null | undefined;
	readonly max_lake_generation_id: number;
	readonly referenced_dataset_count: number;
	readonly authority_tiers?: readonly SourceAuthorityTier[] | undefined;
	readonly emergency_provenance_datasets?: readonly string[] | undefined;
	readonly degraded_datasets?: readonly string[] | undefined;
	readonly macro_carry_forward_days?: number | null | undefined;
}

export interface DataLineageSummaryViewModel {
	readonly alignedBusinessDate: string | null;
	readonly maxLakeGenerationId: number;
	readonly referencedDatasetCount: number;
	readonly authorityTiers: readonly SourceAuthorityTier[];
	readonly emergencyProvenanceDatasets: readonly string[];
	readonly degradedDatasets: readonly string[];
	readonly macroCarryForwardDays: number | null;
}

export function adaptDataLineageSummary(
	raw: DataLineageSummaryWire | null | undefined,
): DataLineageSummaryViewModel | null {
	if (!raw) return null;
	return {
		alignedBusinessDate: raw.aligned_business_date ?? null,
		maxLakeGenerationId: raw.max_lake_generation_id,
		referencedDatasetCount: raw.referenced_dataset_count,
		authorityTiers: raw.authority_tiers ?? [],
		emergencyProvenanceDatasets: raw.emergency_provenance_datasets ?? [],
		degradedDatasets: raw.degraded_datasets ?? [],
		macroCarryForwardDays: raw.macro_carry_forward_days ?? null,
	};
}

export type LineageCapsuleTone = "ok" | "warn" | "danger" | "info";

export interface LineageCapsulePresentation {
	readonly tone: LineageCapsuleTone;
	readonly label: string;
	readonly detail: string;
}

const AUTHORITY_TIER_LABELS: Readonly<Record<SourceAuthorityTier, string>> = {
	statutory_exchange: "交易所法定披露",
	official_macro: "官方宏观口径",
	vendor_modeled: "供应商估算模型",
};

export function describeDataLineageCapsule(summary: DataLineageSummaryViewModel): LineageCapsulePresentation {
	const count = summary.referencedDatasetCount;
	const readyCount = Math.max(0, count - summary.degradedDatasets.length);

	if (summary.emergencyProvenanceDatasets.length > 0) {
		return {
			tone: "danger",
			label: `应急行情源 (${summary.emergencyProvenanceDatasets.length}/${count})`,
			detail: `引用表中含应急源兜底：${summary.emergencyProvenanceDatasets.join("、")}`,
		};
	}
	if (summary.degradedDatasets.length > 0) {
		return {
			tone: "warn",
			label: `辅助表 L3 降级 (${readyCount}/${count})`,
			detail: `降级依赖表：${summary.degradedDatasets.join("、")}`,
		};
	}
	if (summary.authorityTiers.includes("vendor_modeled")) {
		return {
			tone: "info",
			label: `含估算筹码/资金流因子 (${count}/${count})`,
			detail: "策略 AST 依赖包含供应商估算模型列，请结合法定披露源交叉核验。",
		};
	}
	if (summary.authorityTiers.includes("official_macro")) {
		const lagSuffix =
			summary.macroCarryForwardDays !== null && summary.macroCarryForwardDays > 0
				? ` · 宏观顺延 ${summary.macroCarryForwardDays} 日`
				: "";
		return {
			tone: "ok",
			label: `法定+宏观源齐备 (${count}/${count})${lagSuffix}`,
			detail: "策略引用的法定行情表与官方宏观指标表均处于齐备状态。",
		};
	}
	return {
		tone: "ok",
		label: `法定源齐备 (${readyCount}/${count})`,
		detail: "当前策略引用的全部物理表均来自交易所法定披露口径。",
	};
}

const TONE_CLASS: Readonly<Record<LineageCapsuleTone, string>> = {
	ok: "border-(--status-ok-fg)/30 bg-(--status-ok-bg) text-(--status-ok-fg)",
	warn: "border-(--status-warn-fg)/40 bg-(--status-warn-bg) text-(--status-warn-fg)",
	danger: "border-(--risk-critical-fg)/45 bg-(--risk-critical-bg) text-(--risk-critical-fg)",
	info: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary)",
};

export interface DataLineageCapsuleProps {
	readonly summary: DataLineageSummaryViewModel | null | undefined;
	readonly scopeLabel?: string | undefined;
	readonly testId?: string | undefined;
}

/**
 * AST-scoped Data Credibility & Provenance Capsule for `/` and `/portfolio/signals`.
 * Renders human-readable credibility status strictly for the active strategy's
 * referenced datasets instead of whole-lake counts.
 */
export function DataLineageCapsule({ summary, scopeLabel, testId = "data-lineage-capsule" }: DataLineageCapsuleProps) {
	if (!summary || summary.referencedDatasetCount <= 0) return null;
	const presentation = describeDataLineageCapsule(summary);

	return (
		<Popover>
			<PopoverTrigger
				render={
					<button
						type="button"
						data-testid={testId}
						data-lineage-tone={presentation.tone}
						className={`inline-flex h-6 items-center gap-1.5 rounded-(--radius-2) border px-2 font-data text-xs font-medium transition-opacity hover:opacity-90 focus-visible:outline-2 focus-visible:outline-(--border-focus) ${TONE_CLASS[presentation.tone]}`}
					/>
				}
			>
				<DittoIcon
					name={presentation.tone === "danger" || presentation.tone === "warn" ? "warning" : "shield-check"}
					size={12}
				/>
				<span className="whitespace-nowrap">{presentation.label}</span>
			</PopoverTrigger>
			<PopoverContent align="start" className="w-80 space-y-2">
				<div className="flex items-center justify-between border-b border-(--border-subtle) pb-1.5">
					<span className="font-semibold text-(--text-primary)">
						{scopeLabel ? `${scopeLabel} · 数据可信度溯源` : "策略依赖数据可信度溯源"}
					</span>
					<span className="font-tabular text-(--text-tertiary)">代际 #{summary.maxLakeGenerationId}</span>
				</div>
				<p className="text-(--text-secondary)">{presentation.detail}</p>
				<dl className="grid grid-cols-2 gap-x-3 gap-y-1 border-t border-(--border-subtle) pt-2 font-tabular">
					<dt className="text-(--text-tertiary)">对齐业务日</dt>
					<dd className="text-right text-(--text-primary)">{summary.alignedBusinessDate ?? "—"}</dd>
					<dt className="text-(--text-tertiary)">AST 引用表数</dt>
					<dd className="text-right text-(--text-primary)">{summary.referencedDatasetCount} 张</dd>
					<dt className="text-(--text-tertiary)">触达权威层级</dt>
					<dd className="text-right text-(--text-primary)">
						{summary.authorityTiers.length > 0
							? summary.authorityTiers.map((tier) => AUTHORITY_TIER_LABELS[tier]).join(" · ")
							: "—"}
					</dd>
					{summary.macroCarryForwardDays !== null && (
						<>
							<dt className="text-(--text-tertiary)">宏观最大顺延</dt>
							<dd className="text-right text-(--text-primary)">{summary.macroCarryForwardDays} 自然日</dd>
						</>
					)}
				</dl>
				{summary.emergencyProvenanceDatasets.length > 0 && (
					<div className="border-t border-(--border-subtle) pt-1.5 text-(--risk-critical-fg)">
						应急源兜底表：{summary.emergencyProvenanceDatasets.join(", ")}
					</div>
				)}
				{summary.degradedDatasets.length > 0 && (
					<div className="border-t border-(--border-subtle) pt-1.5 text-(--status-warn-fg)">
						降级依赖表：{summary.degradedDatasets.join(", ")}
					</div>
				)}
			</PopoverContent>
		</Popover>
	);
}
