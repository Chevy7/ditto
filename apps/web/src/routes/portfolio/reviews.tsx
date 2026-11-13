import { createFileRoute } from "@tanstack/react-router";
import { AccountReviewWorkspace } from "@/features/portfolio";

/** 解析复盘工作面搜索参数（票 778）：?id= 重开；账户期间+证据参数预填新建。 */
function parseReviewSearch(search: Record<string, unknown>) {
	const value = (key: string): string | undefined => {
		const raw = search[key];
		return typeof raw === "string" && raw.trim() !== "" ? raw : undefined;
	};
	return {
		id: value("id"),
		account_kind: value("account_kind"),
		account_id: value("account_id"),
		session_id: value("session_id"),
		start_date: value("start_date"),
		end_date: value("end_date"),
		evidence: value("evidence"),
	};
}

export const Route = createFileRoute("/portfolio/reviews")({
	validateSearch: parseReviewSearch,
	component: ReviewsRouteComponent,
	staticData: { title: "事后复盘 · 账户期间" },
});

function ReviewsRouteComponent() {
	const search = Route.useSearch();
	return (
		<AccountReviewWorkspace
			prefill={{
				id: search.id,
				accountKind: search.account_kind,
				accountId: search.account_id,
				sessionId: search.session_id,
				startDate: search.start_date,
				endDate: search.end_date,
				evidence: search.evidence,
			}}
		/>
	);
}
