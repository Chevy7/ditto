import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { UnifiedAccountsPage } from "@/features/portfolio";
import { useQueryClockStore } from "@/features/shell";
import { listStrategies, StrategyListPage } from "@/features/strategies";
import { server } from "@/test/setup-msw";
import { PortfolioAccountsWorkflow } from "@/workflows/portfolio-accounts";
import { StrategyStudioWorkflow } from "./strategy-studio-workflow";

vi.mock("@tanstack/react-router", async () => ({
	...(await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router")),
	useNavigate: () => vi.fn(),
	Link: ({ to, children, search }: { to: string; children: ReactNode; search?: { account_id?: string } }) => (
		<a href={search?.account_id ? `${to}?account_id=${search.account_id}` : to}>{children}</a>
	),
}));

const account = (
	<UnifiedAccountsPage
		activeTab="paper"
		initialAccountId="paper-1"
		strategyOptions={[
			{ strategyId: "alpha", name: "原策略" },
			{ strategyId: "beta", name: "新策略" },
		]}
	/>
);

afterEach(() => useQueryClockStore.getState().reset());
async function session() {
	useQueryClockStore.getState().setLiveBoundary("2026-06-05", "POST_CLOSE");
	const [seed] = await listStrategies();
	if (!seed) throw new Error("missing strategy fixture");
	const binding = {
		account_id: "paper-1",
		account_name: "模拟盘一",
		auto_follow: true,
		account_created: false,
		price_mode: "next_open",
	};
	let owner = "alpha";
	const spec = () => ({
		...seed,
		state: owner ? "active" : "archived",
		strategy_id: "alpha",
		name: "原策略",
		auto_follow_paper: !!owner,
		paper_binding: owner === "alpha" ? binding : null,
	});
	const replacement = () => ({
		...seed,
		strategy_id: "beta",
		name: "新策略",
		state: owner === "beta" ? "active" : "draft",
		auto_follow_paper: owner === "beta",
		paper_binding:
			owner === "beta" ? { ...binding, rebound_from_strategy_id: "alpha", rebound_from_strategy_name: "原策略" } : null,
	});
	const setting = () => ({
		...binding,
		strategy_id: owner || "alpha",
		slippage_bps: 5,
		updated_at: null,
		auto_follow: !!owner,
	});
	server.use(
		http.get("/api/v1/strategies", () => HttpResponse.json({ data: { strategies: [spec()] } })),
		http.get("/api/v1/strategies/alpha", () => HttpResponse.json({ data: spec() })),
		http.get("/api/v1/strategies/beta", () => HttpResponse.json({ data: replacement() })),
		http.post("/api/v1/strategies/beta/activate", async ({ request }) => {
			const body: unknown = await request.json();
			if (!body || typeof body !== "object" || !("confirm_rebind" in body) || !body.confirm_rebind) {
				return HttpResponse.json(
					{
						error_code: "PAPER_ACCOUNT_BOUND_CONFLICT",
						message: "账户已绑定",
						details: {
							target_paper_account_id: "paper-1",
							bound_strategy_id: "alpha",
							bound_strategy_name: "原策略",
						},
					},
					{ status: 409 },
				);
			}
			if (!("expected_bound_strategy_id" in body) || body.expected_bound_strategy_id !== "alpha")
				return new HttpResponse(null, { status: 409 });
			owner = "beta";
			return HttpResponse.json({ data: replacement() });
		}),
		http.post("/api/v1/strategies/alpha/archive", () => {
			owner = "";
			return HttpResponse.json({ data: { ...spec(), state: "archived" } });
		}),
		http.get("/api/v1/portfolio/paper/accounts", () =>
			HttpResponse.json({
				data: {
					accounts: [
						{
							account_id: "paper-1",
							account_kind: "paper",
							account_name: "模拟盘一",
							currency: "CNY",
							opened_at: "2026-08-01T00:00:00Z",
							bound_strategy_id: owner || null,
							bound_strategy_name: owner === "alpha" ? "原策略" : owner === "beta" ? "新策略" : null,
						},
					],
				},
			}),
		),
		http.get("/api/v1/portfolio/paper/accounts/paper-1/auto-follow", () => HttpResponse.json({ data: setting() })),
		http.put("/api/v1/portfolio/paper/accounts/paper-1/auto-follow", async ({ request }) => {
			const body: unknown = await request.clone().json();
			if (body && typeof body === "object" && "strategy_portfolio_id" in body && body.strategy_portfolio_id)
				return undefined;
			if (!body || typeof body !== "object" || !("strategy_id" in body) || body.strategy_id !== "beta")
				return new HttpResponse(null, { status: 422 });
			owner = body.strategy_id;
			return HttpResponse.json({ data: setting() });
		}),
	);
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false, staleTime: 60_000 } },
	});
	const { rerender } = render(null, {
		wrapper: ({ children }: { children: ReactNode }) => (
			<QueryClientProvider client={client}>{children}</QueryClientProvider>
		),
	});
	return Object.assign(rerender, { client });
}

const workflow = <PortfolioAccountsWorkflow tab="paper" accountId="paper-1" />;
const openLabel = "已开启（次日开盘）";

it.each(["studio", "list", "active"] as const)(
	"drops the old binding on %s after an account-side replacement without leaving the session",
	async (view) => {
		const visit = await session();
		function open() {
			if (view === "studio") visit(<StrategyStudioWorkflow strategyId="alpha" />);
			else {
				visit(<StrategyListPage />);
				if (view === "active") fireEvent.click(screen.getByRole("button", { name: "已激活" }));
			}
		}
		open();
		if (view === "studio")
			expect(await screen.findByTestId("strategy-v3-activation-readback")).toHaveTextContent("模拟盘一");
		else
			expect(await screen.findByRole("link", { name: openLabel })).toHaveAttribute(
				"href",
				expect.stringContaining("account_id=paper-1"),
			);
		visit(account);
		await waitFor(() => expect(screen.getByLabelText("绑定策略")).toHaveValue("alpha"));
		fireEvent.change(screen.getByLabelText("绑定策略"), { target: { value: "beta" } });
		fireEvent.click(screen.getByRole("button", { name: "保存绑定" }));
		await screen.findByText(/已保存 Paper 自动跟跑配置/);
		open();
		expect(screen.queryByTestId("strategy-v3-activation-readback")).toBeNull();
		expect(screen.queryByRole("link", { name: openLabel })).toBeNull();
		expect(await screen.findByText(/未核实跟跑绑定/)).toBeVisible();
	},
);

it("reads back the account after archiving its strategy in the same session", async () => {
	const visit = await session();
	visit(workflow);
	await waitFor(() => expect(screen.getByLabelText("绑定策略")).toHaveValue("alpha"));
	await waitFor(() => expect(screen.getByTestId("paper-auto-follow-toggle")).toHaveAttribute("aria-checked", "true"));
	visit(<StrategyStudioWorkflow strategyId="alpha" />);
	fireEvent.click(await screen.findByTestId("strategy-v3-archive"));
	fireEvent.click(screen.getByTestId("strategy-v3-archive-confirm"));
	await screen.findByText(/策略已归档（Archived）/);
	visit(workflow);
	await waitFor(() => expect(screen.getByTestId("paper-auto-follow-toggle")).toHaveAttribute("aria-checked", "false"));
	await waitFor(() => expect(screen.getByLabelText("绑定策略")).toHaveValue("alpha"));
	expect(await screen.findByRole("option", { name: /alpha.*不可用/ })).toBeDisabled();
	fireEvent.click(screen.getByTestId("paper-auto-follow-toggle"));
	expect(screen.getByRole("button", { name: "保存绑定" })).toBeDisabled();
	expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeDisabled();
});

it("drops the displaced strategy and stale account selection after a confirmed replacement", async () => {
	const visit = await session();
	visit(account);
	await waitFor(() => expect(screen.getByLabelText("绑定策略")).toHaveValue("alpha"));
	visit(<StrategyListPage />);
	fireEvent.click(screen.getByRole("button", { name: "已激活" }));
	await screen.findByRole("link", { name: openLabel });
	visit(<StrategyStudioWorkflow strategyId="alpha" />);
	await screen.findByTestId("strategy-v3-activation-readback");
	visit(<StrategyStudioWorkflow strategyId="beta" />);
	fireEvent.change(await screen.findByLabelText("Paper 绑定方式"), { target: { value: "bind_existing" } });
	await screen.findByRole("option", { name: /模拟盘一/ });
	fireEvent.change(screen.getByLabelText("目标已有 Paper 账户"), { target: { value: "paper-1" } });
	expect(screen.getByTestId("strategy-v3-activate")).toBeEnabled();
	fireEvent.click(screen.getByTestId("strategy-v3-activate"));
	await screen.findByTestId("strategy-v3-rebind-conflict-dialog");
	fireEvent.click(screen.getByTestId("strategy-v3-confirm-rebind"));
	expect(await screen.findByTestId("strategy-v3-activation-readback")).toHaveTextContent("已从「原策略」换绑");
	visit(<StrategyStudioWorkflow strategyId="alpha" />);
	expect(screen.queryByTestId("strategy-v3-activation-readback")).toBeNull();
	await screen.findByText(/未核实跟跑绑定/);
	visit(<StrategyListPage />);
	fireEvent.click(screen.getByRole("button", { name: "已激活" }));
	expect(screen.queryByRole("link", { name: openLabel })).toBeNull();
	await screen.findByText(/未核实跟跑绑定/);
	visit(account);
	await waitFor(() => expect(screen.getByLabelText("绑定策略")).toHaveValue("beta"));
});

it.each([
	{ account_id: "wrong-account" },
	{ strategy_id: "alpha" },
	{ auto_follow: false },
	{ price_mode: "next_vwap" },
	{ slippage_bps: 0 },
	{ strategy_portfolio_id: "wrong-portfolio" },
])("does not certify a different binding receipt %o or let it trigger a run", async (patch) => {
	const visit = await session();
	let writes = 0;
	let reads = 0;
	const intended = {
		account_id: "paper-1",
		strategy_id: "beta",
		auto_follow: true,
		price_mode: "next_open",
		slippage_bps: 5,
		updated_at: null,
	};
	server.use(
		http.get("/api/v1/portfolio/paper/accounts/paper-1/auto-follow", () => {
			reads++;
			return HttpResponse.json({ data: { ...intended, strategy_id: "alpha" } });
		}),
		http.put("/api/v1/portfolio/paper/accounts/paper-1/auto-follow", () => {
			writes++;
			return HttpResponse.json({ data: { ...intended, ...patch } });
		}),
	);
	visit(account);
	await waitFor(() => expect(screen.getByLabelText("绑定策略")).toHaveValue("alpha"));
	fireEvent.change(screen.getByLabelText("绑定策略"), { target: { value: "beta" } });
	fireEvent.click(screen.getByRole("button", { name: "保存绑定" }));
	await waitFor(() => expect(screen.getByText(/Paper 自动跟跑配置/)).toBeVisible());
	expect(screen.queryByText(/已保存 Paper 自动跟跑配置/)).toBeNull();
	expect(screen.getByText(/回执.*待核/)).toBeVisible();
	expect(await screen.findByText(/当前绑定.*alpha.*5 bps/)).toBeVisible();
	await waitFor(() => expect(reads).toBe(2));
	expect(screen.getByLabelText("绑定策略")).toHaveValue("beta");
	expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeDisabled();
	expect(writes).toBe(1);
});

it("withholds a different account's saved binding on initial read and recovers with a read only", async () => {
	const visit = await session();
	let reads = 0;
	server.use(
		http.get("/api/v1/portfolio/paper/accounts/paper-1/auto-follow", () => {
			reads++;
			return HttpResponse.json({
				data: {
					account_id: reads === 1 ? "other" : "paper-1",
					strategy_id: reads === 1 ? "beta" : "alpha",
					auto_follow: true,
					price_mode: "next_open",
					slippage_bps: 0,
					updated_at: null,
				},
			});
		}),
	);
	visit(account);
	await waitFor(() => expect(reads).toBe(1));
	const again = await screen.findByRole("button", { name: "重读绑定" });
	expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeDisabled();
	expect(screen.getByRole("button", { name: "保存绑定" })).toBeDisabled();
	fireEvent.click(again);
	await waitFor(() => expect(screen.getByLabelText("绑定策略")).toHaveValue("alpha"));
	expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeEnabled();
	expect(reads).toBe(2);
});

it("distinguishes a zero slippage portfolio binding from an empty value", async () => {
	const visit = await session();
	const writes: unknown[] = [];
	server.use(
		http.get("/api/v1/strategy-portfolios", () =>
			HttpResponse.json({ data: { portfolios: [{ portfolio_id: "blend", name: "组合一", status: "active" }] } }),
		),
		http.put("/api/v1/portfolio/paper/accounts/paper-1/auto-follow", async ({ request }) => {
			writes.push(await request.clone().json());
			return undefined;
		}),
	);
	visit(account);
	await screen.findByRole("option", { name: /组合一/ });
	const save = screen.getByRole("button", { name: "保存绑定" });
	await waitFor(() => expect(save).toBeEnabled());
	fireEvent.change(screen.getByLabelText("绑定策略"), { target: { value: "portfolio:blend" } });
	fireEvent.change(screen.getByLabelText("模拟成交价口径"), { target: { value: "next_vwap" } });
	fireEvent.change(screen.getByLabelText("自动跟跑滑点"), { target: { value: "" } });
	expect(save).toBeDisabled();
	fireEvent.change(screen.getByLabelText("自动跟跑滑点"), { target: { value: "0" } });
	fireEvent.click(save);
	await screen.findByText(/已保存 Paper 自动跟跑配置/);
	expect(writes).toEqual([
		{ strategy_id: null, strategy_portfolio_id: "blend", auto_follow: true, price_mode: "next_vwap", slippage_bps: 0 },
	]);
	expect(screen.getByLabelText("绑定策略")).toHaveValue("portfolio:blend");
	expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeEnabled();
});

it.each([409, 503])("keeps the draft while reading the current target after HTTP %i", async (status) => {
	const visit = await session();
	let writes = 0;
	server.use(
		http.put("/api/v1/portfolio/paper/accounts/paper-1/auto-follow", () => {
			writes++;
			return HttpResponse.json(
				{ detail: "other-account" },
				{ status, headers: { "X-Request-ID": "54997531-a013-45e1-9ad1-31496c312b33" } },
			);
		}),
	);
	visit(account);
	await waitFor(() => expect(screen.getByLabelText("绑定策略")).toHaveValue("alpha"));
	fireEvent.change(screen.getByLabelText("绑定策略"), { target: { value: "beta" } });
	fireEvent.click(screen.getByRole("button", { name: "保存绑定" }));
	await screen.findByText(/当前绑定.*alpha.*5 bps/);
	expect(screen.getByText(status === 409 ? /配置未保存/ : /回执待核/)).toBeVisible();
	if (status === 503) {
		expect(screen.getByText(/54997531-a013-45e1-9ad1-31496c312b33/)).toBeVisible();
		expect(screen.queryByText(/other-account/)).toBeNull();
	}
	expect(screen.getByLabelText("绑定策略")).toHaveValue("beta");
	expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeDisabled();
	expect(writes).toBe(1);
});

function barrier() {
	let open = () => {};
	const wait = new Promise<void>((release) => {
		open = release;
	});
	return { wait, open };
}

it("preserves the saved target but blocks saving and running until the live strategy directory recovers", async () => {
	const visit = await session();
	let reads = 0;
	server.use(
		http.get("/api/v1/strategies", () => {
			if (++reads === 1) return HttpResponse.json({ detail: "hidden-list" }, { status: 503 });
			return undefined;
		}),
	);
	visit(workflow);
	await waitFor(() => expect(reads).toBe(1));
	const retry = await screen.findByRole("button", { name: "重读策略目录" });
	expect(screen.getByLabelText("绑定策略")).toHaveValue("alpha");
	expect(screen.getByRole("button", { name: "保存绑定" })).toBeDisabled();
	expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeDisabled();
	fireEvent.click(retry);
	await waitFor(() => expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeEnabled());
	expect(screen.getByLabelText("绑定策略")).toHaveValue("alpha");
	expect(reads).toBe(2);
});

it.each(["receipt", "write"] as const)(
	"reads the last persisted binding when the old editor delays its %s",
	async (late) => {
		const visit = await session();
		const earlier = barrier();
		const later = barrier();
		let writes = 0;
		let reads = 0;
		let target = "alpha";
		const row = () => ({
			account_id: "paper-1",
			strategy_id: target,
			auto_follow: true,
			price_mode: "next_open",
			slippage_bps: 5,
			updated_at: null,
		});
		const url = "/api/v1/portfolio/paper/accounts/paper-1/auto-follow";
		server.use(
			http.get(url, () => {
				reads++;
				return HttpResponse.json({ data: row() });
			}),
			http.put(url, async ({ request }) => {
				const body: unknown = await request.json();
				if (!body || typeof body !== "object" || !("strategy_id" in body) || typeof body.strategy_id !== "string")
					return new HttpResponse(null, { status: 422 });
				const number = ++writes;
				if (number === 1 && late === "write") await earlier.wait;
				target = body.strategy_id;
				const saved = row();
				if (number === 1 && late === "receipt") await earlier.wait;
				if (number === 2 && late === "write") await later.wait;
				return HttpResponse.json({ data: saved });
			}),
		);
		async function choose(id: string) {
			visit(account);
			await waitFor(() => expect(screen.getByRole("button", { name: "保存绑定" })).toBeEnabled());
			fireEvent.change(screen.getByLabelText("绑定策略"), { target: { value: id } });
			fireEvent.click(screen.getByRole("button", { name: "保存绑定" }));
		}
		try {
			await choose("beta");
			await waitFor(() => expect(writes).toBe(1));
			visit(null);
			await choose("alpha");
			await waitFor(() => expect(writes).toBe(2));
			if (late === "receipt") await screen.findByText(/已保存 Paper 自动跟跑配置.*alpha/);
			const before = reads;
			expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeDisabled();
			earlier.open();
			await waitFor(() => expect(reads).toBeGreaterThan(before));
			later.open();
			await waitFor(() => expect(visit.client.isMutating()).toBe(0));
			await waitFor(() => expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeEnabled());
			expect(target).toBe(late === "write" ? "beta" : "alpha");
			expect(screen.getByLabelText("绑定策略")).toHaveValue(target);
			if (late === "write") {
				expect(screen.queryByText(/已保存 Paper 自动跟跑配置.*alpha/)).toBeNull();
				expect(screen.getByText(/跟跑设置已变化.*beta/)).toBeVisible();
			}
			expect(writes).toBe(2);
		} finally {
			earlier.open();
			later.open();
		}
	},
);

it("offers the active version for follow, separately from the latest draft and never-active or malformed rows", async () => {
	const visit = await session();
	const [seed] = await listStrategies();
	if (!seed) throw new Error("missing fixture");
	const active = { ...seed, strategy_id: "alpha", state: "active", name: "运行版一", version: 1 };
	const draft = { ...active, version: 2, name: "未激活版二", state: "draft", parent_version: 1 };
	const inactive = [
		{ ...active, strategy_id: "beta", state: "draft", name: "仅草稿" },
		{ ...active, strategy_id: "other", name: "状态缺失", state: undefined },
	];
	server.use(
		http.get("/api/v1/strategies", ({ request }) =>
			HttpResponse.json({
				data: {
					strategies: [
						new URL(request.url).searchParams.get("state") === "active" &&
						new URL(request.url).searchParams.get("include_prior_active") === "true"
							? active
							: draft,
						...inactive,
					],
				},
			}),
		),
	);
	visit(workflow);
	await waitFor(() => expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeEnabled());
	const menu = screen.getByLabelText("绑定策略");
	expect(menu).toHaveTextContent("运行版一");
	expect(menu).not.toHaveTextContent("未激活版二");
	expect(menu).not.toHaveTextContent("仅草稿");
	expect(menu).not.toHaveTextContent("状态缺失");
	expect(menu).toHaveValue("alpha");
});

it.each(["paused", "archived", undefined])(
	"rechecks the bound portfolio after leaving for a status change to %s",
	async (status) => {
		const visit = await session();
		let state: string | undefined = "active";
		server.use(
			http.get("/api/v1/strategy-portfolios", () =>
				HttpResponse.json({ data: { portfolios: [{ portfolio_id: "blend", name: "组合一", status: state }] } }),
			),
			http.get("/api/v1/portfolio/paper/accounts/paper-1/auto-follow", () =>
				HttpResponse.json({
					data: {
						account_id: "paper-1",
						auto_follow: true,
						strategy_id: "portfolio:blend",
						strategy_portfolio_id: "blend",
						price_mode: "next_open",
						slippage_bps: 5,
						updated_at: null,
					},
				}),
			),
		);
		visit(workflow);
		await waitFor(() => expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeEnabled());
		visit(null);
		state = status;
		await visit.client.invalidateQueries({ queryKey: ["strategy-portfolios"] });
		visit(workflow);
		await screen.findByRole("option", { name: /portfolio:blend.*不可用/ });
		expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeDisabled();
		expect(screen.getByRole("button", { name: "保存绑定" })).toBeDisabled();
	},
);

it.each([
	"wrong strategy",
	"still active",
	"unconfirmed",
	"wrong content",
	"still following",
	"broken binding",
	"missing hash",
] as const)("does not publish a false archive response (%s)", async (fault) => {
	const visit = await session();
	const [active] = await listStrategies();
	if (!active) throw new Error("missing fixture");
	const requestId = "5c76c198-c53d-7b62-8ac0-79dbbd257d35";
	const saved = { ...active, state: "archived", auto_follow_paper: false, paper_binding: null };
	const receipts = {
		"wrong strategy": { ...saved, strategy_id: "beta" },
		"still active": active,
		"wrong content": { ...saved, spec_hash: "different" },
		"still following": { ...saved, auto_follow_paper: true },
		"broken binding": { ...saved, paper_binding: {} },
		"missing hash": { ...saved, spec_hash: undefined },
	};
	let reads = 0;
	server.use(
		http.get("/api/v1/strategies/alpha", () => {
			reads++;
			return undefined;
		}),
		http.post("/api/v1/strategies/alpha/archive", () =>
			fault === "unconfirmed"
				? HttpResponse.json(
						{ detail: "private archive details", request_id: "private-note-do-not-copy" },
						{ status: 503, headers: { "X-Request-ID": requestId } },
					)
				: HttpResponse.json({
						data: receipts[fault],
					}),
		),
	);
	visit(<StrategyStudioWorkflow strategyId="alpha" />);
	fireEvent.click(await screen.findByTestId("strategy-v3-archive"));
	const before = reads;
	fireEvent.click(screen.getByTestId("strategy-v3-archive-confirm"));
	const response = await screen.findByText(/归档结果待核对/);
	expect(screen.queryByText(/策略已归档（Archived）/)).toBeNull();
	expect(screen.queryByText(/private archive details/)).toBeNull();
	if (fault === "unconfirmed") {
		expect(response).toHaveTextContent(requestId);
		expect(response).not.toHaveTextContent("private-note-do-not-copy");
	}
	await waitFor(() => expect(reads).toBeGreaterThan(before));
	expect(await screen.findByTestId("strategy-v3-state-pill")).toHaveTextContent("已激活");
});

it("blocks saving the old binding after the archive commits and before its response", async () => {
	const visit = await session();
	const [seed] = await listStrategies();
	if (!seed) throw new Error("missing strategy");
	const delayed = barrier();
	let archived = false;
	let puts = 0;
	server.use(
		http.get("/api/v1/strategies", () => HttpResponse.json({ data: { strategies: archived ? [] : [seed] } })),
		http.post("/api/v1/strategies/alpha/archive", async () => {
			archived = true;
			await delayed.wait;
			return HttpResponse.json({ data: { ...seed, auto_follow_paper: false, state: "archived", paper_binding: null } });
		}),
		http.put("/api/v1/portfolio/paper/accounts/paper-1/auto-follow", () => {
			puts++;
			return new HttpResponse(null, { status: 409 });
		}),
	);
	try {
		visit(workflow);
		await waitFor(() => expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeEnabled());
		visit(<StrategyStudioWorkflow strategyId="alpha" />);
		fireEvent.click(await screen.findByTestId("strategy-v3-archive"));
		fireEvent.click(screen.getByTestId("strategy-v3-archive-confirm"));
		await waitFor(() => expect(archived).toBe(true));
		visit(workflow);
		await waitFor(() => expect(screen.getByLabelText("绑定策略")).toHaveValue("alpha"));
		const save = screen.getByRole("button", { name: "保存绑定" });
		expect(save).toBeDisabled();
		expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeDisabled();
		fireEvent.click(save);
		delayed.open();
		await screen.findByRole("option", { name: /alpha.*不可用/ });
		expect(save).toBeDisabled();
		expect(puts).toBe(0);
	} finally {
		delayed.open();
	}
});

function installPortfolioDirectory(seed: Awaited<ReturnType<typeof listStrategies>>[number]) {
	const first = { ...seed, state: "active", version: 1, strategy_id: "seed_etf_macro_rotation", name: "轮动运行版" };
	const second = { ...first, strategy_id: "seed_smallcap_alpha", name: "小盘运行版" };
	const replacement = { ...first, strategy_id: "substitute", name: "备选运行版" };
	const draft = { ...first, state: "draft", version: 2, name: "轮动新草稿" };
	server.use(
		http.get("/api/v1/strategies", ({ request }) => {
			const q = new URL(request.url).searchParams;
			const rows =
				q.get("state") === "active"
					? q.get("include_prior_active") === "true"
						? [first, second, replacement]
						: [second, replacement]
					: [draft, second, replacement];
			return HttpResponse.json({ data: { strategies: rows } });
		}),
	);
}

it("names an unavailable member and never changes its weight out of sight", async () => {
	const visit = await session();
	let received: unknown = null;
	server.use(
		http.put("/api/v1/strategy-portfolios/sp-default-blend", async ({ request }) => {
			received = await request.json();
			return new HttpResponse(null, { status: 409 });
		}),
	);
	visit(<StrategyListPage />);
	fireEvent.click(await screen.findByTestId("strategy-workspace-tab-portfolios"));
	fireEvent.click(await screen.findByTestId("portfolio-edit-sp-default-blend"));
	fireEvent.change(screen.getByLabelText("策略配权模式"), { target: { value: "fixed" } });
	const remove = await screen.findByRole("button", { name: "移除 seed_etf_macro_rotation" });
	expect(screen.queryByRole("button", { name: "一键等分固定权重" })).toBeNull();
	expect(screen.getByTestId("portfolio-form-submit")).toBeDisabled();
	fireEvent.change(screen.getByLabelText("组合状态"), { target: { value: "paused" } });
	const submit = screen.getByTestId("portfolio-form-submit");
	expect(submit).toBeDisabled();
	fireEvent.click(submit);
	expect(received).toBeNull();
	fireEvent.change(screen.getByLabelText("策略配权模式"), { target: { value: "inverse_vol" } });
	expect(submit).toBeEnabled();
	fireEvent.click(submit);
	await waitFor(() =>
		expect(received).toMatchObject({
			status: "paused",
			weighting_mode: "inverse_vol",
			members: [
				{ strategy_id: "seed_etf_macro_rotation", fixed_weight: null },
				{ strategy_id: "seed_smallcap_alpha", fixed_weight: null },
			],
		}),
	);
	await waitFor(() => expect(visit.client.isMutating()).toBe(0));
	fireEvent.click(remove);
	expect(remove).not.toBeInTheDocument();
	expect(screen.getByRole("button", { name: "移除 seed_smallcap_alpha" })).toBeEnabled();
});

it("keeps portfolio choices recoverable when checking producers fails", async () => {
	const visit = await session();
	const [seed] = await listStrategies();
	if (!seed) throw new Error("missing strategy");
	installPortfolioDirectory(seed);
	let fail = true;
	server.use(
		http.get("/api/v1/strategies", ({ request }) => {
			if (!fail || new URL(request.url).searchParams.get("include_prior_active") !== "true") return undefined;
			return new HttpResponse(null, {
				status: 503,
				headers: { "X-Request-ID": "bd00d853-fbc4-44d0-817a-1d3b281d7263" },
			});
		}),
	);
	visit(<StrategyListPage />);
	fireEvent.click(await screen.findByTestId("strategy-workspace-tab-portfolios"));
	fireEvent.click(await screen.findByTestId("portfolio-edit-sp-default-blend"));
	const retry = await screen.findByRole("button", { name: "重试成员目录" });
	expect(screen.getByTestId("portfolio-form-submit")).toBeDisabled();
	expect(screen.getByText(/bd00d853-fbc4-44d0-817a-1d3b281d7263/)).toBeVisible();
	expect(screen.queryByText(/当前暂无 Active 策略/)).toBeNull();
	fail = false;
	fireEvent.click(retry);
	expect(await screen.findByTestId("portfolio-member-toggle-seed_etf_macro_rotation")).toHaveAttribute(
		"aria-pressed",
		"true",
	);
	expect(screen.getByTestId("portfolio-form-submit")).toBeEnabled();
});

it("edits the signal-producing version under a newer draft without hidden portfolio weights", async () => {
	const visit = await session();
	const [seed] = await listStrategies();
	if (!seed) throw new Error("missing strategy");
	installPortfolioDirectory(seed);
	let submitted: unknown = null;
	server.use(
		http.put("/api/v1/strategy-portfolios/sp-default-blend", async ({ request }) => {
			submitted = await request.json();
			return HttpResponse.json({ detail: "stop after inspecting the chosen members" }, { status: 422 });
		}),
	);
	visit(<StrategyListPage />);
	fireEvent.click(await screen.findByTestId("strategy-workspace-tab-portfolios"));
	fireEvent.click(await screen.findByTestId("portfolio-create-open"));
	const create = await screen.findByTestId("portfolio-member-toggle-seed_etf_macro_rotation");
	expect(create).toHaveTextContent("轮动运行版");
	expect(create).toHaveTextContent("v1");
	expect(create).not.toHaveTextContent("轮动新草稿");
	fireEvent.click(create);
	expect(create).toHaveAttribute("aria-pressed", "true");
	fireEvent.click(screen.getByRole("button", { name: "取消" }));
	fireEvent.click(screen.getByTestId("portfolio-edit-sp-default-blend"));
	const current = screen.getByTestId("portfolio-member-toggle-seed_etf_macro_rotation");
	expect(current).toHaveAttribute("aria-pressed", "true");
	fireEvent.change(screen.getByLabelText("策略配权模式"), { target: { value: "fixed" } });
	fireEvent.click(screen.getByRole("button", { name: "一键等分固定权重" }));
	expect(screen.getByLabelText("轮动运行版 固定权重")).toHaveValue(0.5);
	fireEvent.click(current);
	expect(screen.queryByLabelText("轮动运行版 固定权重")).toBeNull();
	expect(screen.getByTestId("portfolio-form-submit")).toBeDisabled();
	fireEvent.click(screen.getByTestId("portfolio-member-toggle-substitute"));
	fireEvent.change(screen.getByLabelText("小盘运行版 固定权重"), { target: { value: "0.4" } });
	fireEvent.change(screen.getByLabelText("备选运行版 固定权重"), { target: { value: "0.6" } });
	fireEvent.click(screen.getByTestId("portfolio-form-submit"));
	await waitFor(() =>
		expect(submitted).toMatchObject({
			members: [
				{ strategy_id: "seed_smallcap_alpha", fixed_weight: 0.4 },
				{ strategy_id: "substitute", fixed_weight: 0.6 },
			],
		}),
	);
	await screen.findByText(/stop after inspecting/);
});

it.each(["pause", "delete"] as const)(
	"follows a real portfolio edit through a delayed lost receipt (%s)",
	async (operation) => {
		const visit = await session();
		const [seed] = await listStrategies();
		if (!seed) throw new Error("missing strategy");
		installPortfolioDirectory(seed);
		const delayed = barrier();
		const id = "sp-default-blend";
		let changed = false;
		let confirmedReads = 0;
		const lose = async () => {
			changed = true;
			await delayed.wait;
			return HttpResponse.json({ detail: "not safe" }, { status: 503 });
		};
		server.use(
			http.get("/api/v1/strategy-portfolios", ({ request }) => {
				if (!changed) return undefined;
				if (new URL(request.url).searchParams.get("status") === "active") confirmedReads++;
				return HttpResponse.json({ data: { portfolios: [] } });
			}),
			http.put("/api/v1/strategy-portfolios/" + id, async ({ request }) => {
				const body: unknown = await request.json();
				if (!body || typeof body !== "object" || !("status" in body) || body.status !== "paused")
					return new HttpResponse(null, { status: 422 });
				return lose();
			}),
			http.delete("/api/v1/strategy-portfolios/" + id, lose),
			http.get("/api/v1/portfolio/paper/accounts/paper-1/auto-follow", () =>
				HttpResponse.json({
					data: {
						account_id: "paper-1",
						auto_follow: true,
						strategy_id: "portfolio:" + id,
						strategy_portfolio_id: id,
						price_mode: "next_open",
						slippage_bps: 5,
						updated_at: null,
					},
				}),
			),
		);
		try {
			visit(workflow);
			await waitFor(() => expect(screen.getByRole("button", { name: "立即按日跟跑" })).toBeEnabled());
			visit(<StrategyListPage />);
			fireEvent.click(await screen.findByTestId("strategy-workspace-tab-portfolios"));
			if (operation === "pause") {
				fireEvent.click(await screen.findByTestId("portfolio-edit-" + id));
				fireEvent.change(screen.getByRole("combobox", { name: /组合状态/ }), { target: { value: "paused" } });
				fireEvent.click(screen.getByTestId("portfolio-form-submit"));
			} else {
				fireEvent.click(await screen.findByTestId("portfolio-delete-" + id));
				fireEvent.click(screen.getByTestId("portfolio-delete-confirm-" + id));
			}
			await waitFor(() => expect(changed).toBe(true));
			visit(workflow);
			await waitFor(() => expect(screen.getByLabelText("绑定策略")).toHaveValue("portfolio:" + id));
			const run = screen.getByRole("button", { name: "立即按日跟跑" });
			const save = screen.getByRole("button", { name: "保存绑定" });
			expect(run).toBeDisabled();
			expect(save).toBeDisabled();
			delayed.open();
			await screen.findByRole("option", { name: /portfolio:sp-default-blend.*不可用/ });
			expect(confirmedReads).toBe(1);
			expect(run).toBeDisabled();
			expect(save).toBeDisabled();
		} finally {
			delayed.open();
		}
	},
);
