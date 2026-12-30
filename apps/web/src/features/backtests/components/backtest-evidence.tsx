import { useState } from "react";
import { Button } from "@/components/ui/button";
import { IdentityText } from "@/components/ui/identity-text";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";

const fieldLabels = new Map([
	["data_catalog_identities", "逐标的来源"],
	["instrument_id", "标的编号"],
	["source_snapshot_id", "来源快照"],
	["data_hash", "数据摘要"],
	["date_range", "覆盖日期"],
	["source", "数据来源"],
	["cost_model", "成本模型"],
	["total_fees", "费用合计"],
	["research_snapshot_id", "研究快照"],
]);

function literal(value: unknown, field?: string) {
	if (
		field === "date_range" &&
		Array.isArray(value) &&
		value.length === 2 &&
		value.every((day: unknown) => typeof day === "string" && isValidIsoCalendarDate(day))
	) {
		return value.join(" 至 ");
	}
	if (value == null) return "—";
	if (typeof value === "string" && value.trim()) return <IdentityText value={value} />;
	return JSON.stringify(value);
}

// Expand one level of the report's JSON. Keep deeper settings intact, including empty lists.
function recordValue(value: unknown) {
	if (value === null || typeof value !== "object" || Array.isArray(value)) return literal(value);
	const entries = Object.entries(value);
	if (!entries.length) return "{}";
	return (
		<div className="flex flex-wrap gap-x-3 gap-y-0.5">
			{entries.map(([key, item]) => (
				<span key={key} className="min-w-0">
					<span className="text-(--color-foreground-secondary)">{fieldLabels.get(key) ?? key} </span>
					<span>{literal(item, key)}</span>
				</span>
			))}
		</div>
	);
}

export function BacktestEvidence({
	fields,
}: {
	readonly fields: Readonly<Record<string, unknown>> | null | undefined;
}) {
	const entries = Object.entries(fields ?? {});
	if (!entries.length) return <p className="text-(--color-foreground-secondary)">未记录</p>;
	return (
		<dl className="grid grid-cols-[fit-content(35%)_minmax(0,1fr)] gap-x-3 gap-y-1 text-(--color-foreground)">
			{entries.map(([key, value]) => (
				<div key={key} className="contents">
					<dt className="break-all text-(--color-foreground-secondary)">{fieldLabels.get(key) ?? key}</dt>
					<dd className="min-w-0 break-all font-data">
						{Array.isArray(value) && value.length > 0 ? <EvidenceList values={value} /> : recordValue(value)}
					</dd>
				</div>
			))}
		</dl>
	);
}

const pageSize = 12;

function EvidenceList({ values }: { readonly values: readonly unknown[] }) {
	const [offset, setOffset] = useState(0);
	const start = offset < values.length ? offset : 0;
	const end = Math.min(start + pageSize, values.length);
	// Audit records may repeat verbatim, including real zeros and missing entries.
	const seen = new Map<string, number>();
	const records = values.slice(start, end).map((item) => {
		const identity = JSON.stringify(item);
		const occurrence = (seen.get(identity) ?? 0) + 1;
		seen.set(identity, occurrence);
		return <li key={`${identity}:${occurrence}`}>{recordValue(item)}</li>;
	});
	return (
		<>
			{values.length > pageSize && (
				<div className="flex flex-wrap items-center gap-2">
					<Button size="sm" variant="outline" disabled={start === 0} onClick={() => setOffset(start - pageSize)}>
						上一页
					</Button>
					<span aria-live="polite">
						{start + 1}–{end} / {values.length}
					</span>
					<Button size="sm" variant="outline" disabled={end === values.length} onClick={() => setOffset(end)}>
						下一页
					</Button>
				</div>
			)}
			<ol start={start + 1} className="list-decimal space-y-1 pl-5">
				{records}
			</ol>
		</>
	);
}
