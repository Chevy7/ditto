import { Link, useRouter } from "@tanstack/react-router";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { buildBacktestCompareHref } from "@/lib/recent-research";
import { shortIdentity } from "@/lib/short-identity";
import { useReportClock } from "../hooks/use-report-comparison";

export type ComparisonOrigin = "catalog" | "automatic" | "snapshot";

interface ComparisonReportLinkProps {
	readonly runId: string;
	readonly runIds: readonly string[];
	readonly origin: ComparisonOrigin;
	readonly baseline: string | null;
	readonly variant: string | null;
	readonly from: string;
	readonly to: string;
	readonly pinnedDate: string | null;
}

// Historical and automatic selections belong to this tab. Replaying them as an
// explicit pair would pin a default or carry it into a different business clock.
export function ComparisonReportLink({
	runId,
	runIds,
	origin,
	baseline,
	variant,
	from,
	to,
	pinnedDate,
}: ComparisonReportLinkProps) {
	const clock = useReportClock();
	const router = useRouter({ warn: false });
	const ids = clock || origin === "automatic" ? [] : runIds;
	const search = {
		tab: "overview" as const,
		...(!clock && {
			...(origin === "automatic" && { comparison: "automatic" as const }),
			...(origin === "catalog" && { comparison: "session" as const }),
			...(ids.length > 0 && baseline && { baseline }),
			...(ids.length > 0 && variant && { variant }),
			...(isValidIsoCalendarDate(from) && { from }),
			...(isValidIsoCalendarDate(to) && { to }),
			...(pinnedDate && isValidIsoCalendarDate(pinnedDate) && { pinnedDate }),
		}),
	};
	const className =
		"break-all font-data text-(--text-primary) underline-offset-2 hover:text-(--brand-accent) hover:underline";
	return router ? (
		<Link
			to="/research/backtests/$id"
			params={{ id: runId }}
			search={ids.length ? { ...search, runs: ids.join(",") } : search}
			title={runId}
			className={className}
		>
			{shortIdentity(runId)}
		</Link>
	) : (
		<a
			title={runId}
			className={className}
			href={buildBacktestCompareHref({ ...search, primaryRunId: runId, runs: ids })}
		>
			{shortIdentity(runId)}
		</a>
	);
}
