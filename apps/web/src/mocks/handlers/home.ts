import { HttpResponse, http, type RequestHandler } from "msw";
import {
	mockAgentFindings,
	mockDataHealth,
	mockDecisionBanner,
	mockHomeAlerts,
	mockHomePulse,
	mockMarketIndices,
	mockMarketPulseMetrics,
	mockPendingActions,
	mockRecentSignals,
} from "../fixtures/home";

export const closeReadinessHandler = http.get("/api/v1/ingestion/close-readiness", ({ request }) =>
	HttpResponse.json({
		data: {
			trade_date: new URL(request.url).searchParams.get("trade_date") ?? "2026-07-02",
			checked_at: "2026-07-02T14:00:00Z",
			calendar_status: "open",
			datasets: [],
			deadlines: [],
			mail: [],
			workstation_baseline: {
				baseline_id: "a".repeat(64),
				scope_through: { csi_a_share: "2026-09-30", csi_etf_broad: "2026-09-30" },
			},
		},
	}),
);

export const homeHandlers: RequestHandler[] = [
	closeReadinessHandler,
	http.get("/api/home/pulse", () => {
		return HttpResponse.json(mockHomePulse);
	}),

	http.get("/api/home/decision-banner", () => {
		return HttpResponse.json(mockDecisionBanner);
	}),

	http.get("/api/home/pending-actions", () => {
		return HttpResponse.json({ actions: mockPendingActions });
	}),

	http.get("/api/home/alerts", () => {
		return HttpResponse.json({ alerts: mockHomeAlerts });
	}),

	http.get("/api/home/signals/recent", () => {
		return HttpResponse.json({ signals: mockRecentSignals });
	}),

	http.get("/api/home/agent-findings", () => {
		return HttpResponse.json({ findings: mockAgentFindings });
	}),

	http.get("/api/home/data-health", () => {
		return HttpResponse.json({ providers: mockDataHealth });
	}),

	http.get("/api/market/indices", () => {
		return HttpResponse.json({ indices: mockMarketIndices });
	}),

	http.get("/api/home/pulse-metrics", () => {
		return HttpResponse.json({ metrics: mockMarketPulseMetrics });
	}),
];
