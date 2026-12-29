import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/entities/query-clock";
import { server } from "@/test/setup-msw";
import { SystemAlertCapsule } from "./system-alert-capsule";

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		Link: ({ children, to, ...props }: { children: ReactNode; to: string; [key: string]: unknown }) => (
			<a href={to} {...props}>
				{children}
			</a>
		),
	};
});

const readiness = (useKey: string, status: string) => ({
	use_key: useKey,
	label: useKey,
	status,
	latest_available_date: null,
	required_datasets: [],
	missing_datasets: [],
	degraded_datasets: [],
	recovery_action: null,
});

const healthPayload = (overallStatus: string, uses: ReturnType<typeof readiness>[], circuitOpen = false) => ({
	data: {
		overall_status: overallStatus,
		use_readiness: uses,
		waves: [],
		affected_uses: [],
		current_clock: { as_of_date: "2026-12-18", phase: "PRE_OPEN" },
		intraday: { primary_source: { provider: "eltdx", circuit_open: circuitOpen } },
	},
});

const serveHealth = (overallStatus: string, uses: ReturnType<typeof readiness>[]) =>
	server.use(http.get("/api/v1/system/data-health", () => HttpResponse.json(healthPayload(overallStatus, uses))));

function renderCapsule() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const view = render(
		<QueryClientProvider client={client}>
			<SystemAlertCapsule />
		</QueryClientProvider>,
	);
	return { ...view, settled: () => waitFor(() => expect(client.isFetching()).toBe(0)) };
}

describe("SystemAlertCapsule", () => {
	afterEach(() => {
		server.resetHandlers();
		useQueryClockStore.getState().reset();
	});

	it("counts every non-ready data use, links to /system and is critical when the system is", async () => {
		serveHealth("critical", [
			readiness("market_watch", "not_initialized"),
			readiness("review", "ready"),
			readiness("selection", "blocked"),
		]);
		renderCapsule();
		const capsule = await screen.findByTestId("system-alert-capsule");
		expect(capsule).toHaveTextContent("系统 2 条警示");
		expect(capsule).toHaveAttribute("href", "/system");
		expect(capsule.className).toContain("bg-(--color-risk-critical-bg)");
		expect(capsule).toHaveAccessibleName(/数据用途未就绪/);
		act(() => useQueryClockStore.getState().enterHistorical("2026-06-05", "POST_CLOSE"));
		expect(screen.queryByTestId("system-alert-capsule")).toBeNull();
		serveHealth("degraded", [readiness("selection", "degraded")]);
		act(() => useQueryClockStore.getState().returnToLive());
		expect(screen.queryByText("系统 2 条警示")).toBeNull();
		expect(await screen.findByTestId("system-alert-capsule")).toHaveTextContent("系统 1 条警示");
	});

	it("is a warning while the system is only degraded and silent once it is healthy", async () => {
		serveHealth("degraded", [readiness("review", "ready"), readiness("selection", "degraded")]);
		const first = renderCapsule();
		const capsule = await screen.findByTestId("system-alert-capsule");
		expect(capsule).toHaveTextContent("1 条警示");
		expect(capsule.className).toContain("bg-(--color-risk-warning-bg)");
		first.unmount();

		// Hidden while loading, and never rendered for a healthy system.
		serveHealth("healthy", [readiness("review", "ready")]);
		const healthy = renderCapsule();
		expect(screen.queryByTestId("system-alert-capsule")).toBeNull();
		await healthy.settled();
		expect(screen.queryByTestId("system-alert-capsule")).toBeNull();
	});

	it("reads a healthy system with its intraday primary source down the way the system page does", async () => {
		server.use(
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json(healthPayload("healthy", [readiness("review", "ready")], true)),
			),
		);
		renderCapsule();
		const capsule = await screen.findByTestId("system-alert-capsule");
		expect(capsule).toHaveTextContent("盘中主源熔断");
		expect(capsule.className).toContain("bg-(--color-risk-warning-bg)");
	});

	it("reports a failed health read instead of hiding it", async () => {
		server.use(http.get("/api/v1/system/data-health", () => HttpResponse.json({ detail: "down" }, { status: 500 })));
		renderCapsule();
		expect(await screen.findByTestId("system-alert-capsule")).toHaveTextContent("系统状态读取失败");
	});
});
