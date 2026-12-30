import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import { universeKeys } from "../queries/universe-queries";
import { FactorUniverseDrawer } from "./factor-lab-drawers";

const url = "/api/v1/markets/universes";
const pool = { universe_id: "core", name: "核心", universe_type: "custom" };
const down = () => new HttpResponse(null, { status: 503 });
const remove = (id: number) => screen.getByTestId(`factor-universe-remove-member-${id}`);
const del = () => screen.getByTestId("factor-universe-delete-btn");
async function openPool(ids: number[]) {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	server.use(
		http.get(url, () => HttpResponse.json({ data: [pool] })),
		http.get(`${url}/core/members`, () => HttpResponse.json({ data: ids.map((instrument_id) => ({ instrument_id })) })),
	);
	render(
		<QueryClientProvider client={client}>
			<FactorUniverseDrawer
				open
				onOpenChange={vi.fn()}
				selectedUniverseId="core"
				asOfDate="2026-05-11"
				onSelectUniverse={vi.fn()}
			/>
		</QueryClientProvider>,
	);
	await waitFor(() => expect(del()).toBeEnabled());
	return client;
}

it("locks cached member and delete actions while the directory is paused or failed", async () => {
	const client = await openPool([101, 102]);
	try {
		onlineManager.setOnline(false);
		await act(() => client.invalidateQueries({ queryKey: universeKeys.list() }));
		await waitFor(() => expect(del()).toBeDisabled());
		expect(remove(101)).toBeDisabled();
		server.use(http.get(url, down));
	} finally {
		onlineManager.setOnline(true);
	}
	await screen.findByTestId("factor-universe-error");
	expect(del()).toBeDisabled();
	expect(remove(101)).toBeDisabled();
});
it("rereads after a committed PUT loses its reply, never writing a stale replacement", async () => {
	const ids = [101];
	const user = userEvent.setup();
	await openPool(ids);
	expect(remove(101)).toBeDisabled();
	expect(screen.getByText(/最后一名成员/)).toBeVisible();
	const writes: string[][] = [];
	let readingFailed = false;
	server.use(
		http.get("/api/v1/instruments", () =>
			HttpResponse.json({
				data: [102, 103].map((instrument_id, i) => ({
					instrument_id,
					ticker: i ? "000002" : "000001",
					name: i ? "万科" : "平安银行",
					asset_class: "stock",
					exchange: "SZSE",
					is_active: true,
				})),
			}),
		),
		http.get(`${url}/core/members`, () =>
			readingFailed ? down() : HttpResponse.json({ data: ids.map((instrument_id) => ({ instrument_id })) }),
		),
		http.put(`${url}/core`, async ({ request }) => {
			const payload = await request.json();
			if (!payload || typeof payload !== "object" || !("members" in payload) || !Array.isArray(payload["members"]))
				throw new Error("missing members");
			writes.push(payload["members"]);
			ids.splice(0, ids.length, ...payload["members"].map(Number));
			if (writes.length === 1) {
				readingFailed = true;
				return down();
			}
			return HttpResponse.json({ data: pool });
		}),
	);
	const add = async (code: string) => {
		const combo = screen.getByRole("combobox", { name: /添加池成员/ });
		await user.clear(combo);
		await user.type(combo, code);
		await user.keyboard("{Enter}");
		await user.click(screen.getByTestId("factor-universe-add-member-btn"));
	};
	await add("000001");
	expect(await screen.findByText(/成员修改未确认/)).not.toHaveTextContent("读取失败");
	expect(del()).toBeDisabled();
	expect(screen.getByTestId("factor-universe-add-member-btn")).toBeDisabled();
	readingFailed = false;
	fireEvent.click(await screen.findByRole("button", { name: "重查成员" }));
	await waitFor(() => expect(remove(102)).toBeEnabled());
	await add("000002");
	await waitFor(() =>
		expect(writes).toEqual([
			["101", "102"],
			["101", "102", "103"],
		]),
	);
	await waitFor(() => expect(screen.queryByText(/成员修改未确认/)).toBeNull());
});

it("keeps an unconfirmed delete open and withdraws the old success message", async () => {
	await openPool([101, 102, 103]);
	server.use(
		http.put(`${url}/core`, () => HttpResponse.json({ data: pool })),
		http.delete(`${url}/core`, () => HttpResponse.json({ data: { deleted: false } })),
	);
	fireEvent.click(remove(103));
	await screen.findByText(/已从 核心 移除/);
	fireEvent.click(del());
	fireEvent.click(screen.getByRole("button", { name: "确认删除 core" }));
	await screen.findByText(/删除未确认/);
	expect(screen.queryByText(/已从 核心 移除/)).toBeNull();
});
