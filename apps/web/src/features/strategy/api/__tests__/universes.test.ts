// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchUniverseOptions } from "../universes";

afterEach(() => {
	vi.unstubAllGlobals();
});

describe("fetchUniverseOptions", () => {
	it("reads the declared universe catalog through the generated contract path", async () => {
		const calls: Request[] = [];
		const fetchMock = vi.fn<typeof fetch>(async (input) => {
			calls.push(input as Request);
			return new Response(
				JSON.stringify({
					data: [
						{ universe_id: "csi_a_share", name: "A股全市场", universe_type: "derived" },
						{ universe_id: "csi_etf_broad", name: "境内股票宽基 ETF", universe_type: "derived" },
					],
				}),
				{ status: 200, headers: { "Content-Type": "application/json" } },
			);
		});
		vi.stubGlobal("fetch", fetchMock);

		const options = await fetchUniverseOptions();

		expect(new URL(calls[0]!.url).pathname).toBe("/api/v1/universes");
		expect(options).toEqual([
			{ universeId: "csi_a_share", name: "A股全市场" },
			{ universeId: "csi_etf_broad", name: "境内股票宽基 ETF" },
		]);
	});

	it("keeps manual input available when the catalog is empty", async () => {
		const fetchMock = vi.fn<typeof fetch>(
			async () =>
				new Response(JSON.stringify({ data: [] }), {
					status: 200,
					headers: { "Content-Type": "application/json" },
				}),
		);
		vi.stubGlobal("fetch", fetchMock);

		await expect(fetchUniverseOptions()).resolves.toEqual([]);
	});
});
