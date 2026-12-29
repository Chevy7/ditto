import "@/test/setup-msw";
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { HttpResponse, http } from "msw";
import { expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { signalPackageQuery } from "./signal-package-queries";

it.each([
	["historical", "manual-1", false],
	["live", undefined, false],
	["live", "manual-1", true],
] as const)("%s / %s 保留原始信号缓存，仅在实时指定账户时展示独立否决", async (clockMode, manualAccountId, visible) => {
	const data = { veto_count: 1, signals: [{ is_vetoed: true, veto_reason_code: "other" }] };
	server.use(http.get("/api/v1/portfolio/signals/today", () => HttpResponse.json({ data })));
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const options = signalPackageQuery({
		signalDate: "2026-12-15",
		clockAsOfDate: "2026-12-15",
		clockMode,
		manualAccountId,
		phase: "POST_CLOSE",
	});
	const observer = new QueryObserver(client, options);
	try {
		const result = await observer.refetch({ throwOnError: true });
		expect(result.data).toEqual(
			visible ? data : { veto_count: null, signals: [{ is_vetoed: null, veto_reason_code: null }] },
		);
		expect(client.getQueryData(options.queryKey)).toEqual(data);
	} finally {
		observer.destroy();
		client.clear();
	}
});
