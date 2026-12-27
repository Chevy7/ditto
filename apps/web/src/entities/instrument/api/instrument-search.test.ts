import { HttpResponse, http } from "msw";
import { expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { readInstrumentLabels } from "./instrument-search";

it("requests bounded id pages, not a search that drops unlisted holdings or changes the order", async () => {
	const calls: string[][] = [];
	server.use(
		http.get("/api/v1/instruments", ({ request }) => {
			const q = new URL(request.url).searchParams;
			calls.push(q.getAll("instrument_ids"));
			expect(q.has("search")).toBe(false);
			expect(q.has("is_active")).toBe(false);
			return HttpResponse.json({
				data: [
					{ instrument_id: 2, name: "中芯国际", ticker: "688981", is_active: false },
					{ instrument_id: 1, name: "贵州茅台", ticker: "600519" },
					{ instrument_id: 999, name: "无关", ticker: "000999" },
				],
			});
		}),
	);
	const signal = new AbortController().signal;
	const labels = await readInstrumentLabels(
		Array.from({ length: 101 }, (_, i) => i + 1),
		signal,
	);
	expect(calls.map((c) => c.length)).toEqual([100, 1]);
	expect(calls[1]).toEqual(["101"]);
	expect([...labels.keys()].sort()).toEqual([1, 2]);
	expect(labels.get(2)).toEqual({ name: "中芯国际", ticker: "688981" });
	expect((await readInstrumentLabels([], signal)).size).toBe(0);
	expect(calls).toHaveLength(2);
});
