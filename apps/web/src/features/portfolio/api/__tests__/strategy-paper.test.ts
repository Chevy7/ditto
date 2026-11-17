import { afterEach, describe, expect, it, vi } from "vitest";
import { capturedRequest, requestPath } from "@/test/request";
import {
	authorizeStrategyPaper,
	fetchStrategyHandoffOptions,
	fetchStrategyVersionOptions,
	handoffStrategyPaper,
} from "../strategy-paper";

function fetchMock(body: unknown, status = 200) {
	return vi.fn<typeof fetch>(
		async () =>
			new Response(JSON.stringify({ data: body }), {
				status,
				headers: { "Content-Type": "application/json" },
			}),
	);
}

afterEach(() => {
	vi.unstubAllGlobals();
});

describe("fetchStrategyHandoffOptions", () => {
	it("returns the selectable strategies", async () => {
		const fetch = fetchMock([
			{
				strategy_id: "momentum",
				name: "动量",
				spec_json: {},
				version: 1,
				status: "published",
				created_at: "",
				tags: [],
			},
		]);
		vi.stubGlobal("fetch", fetch);

		await expect(fetchStrategyHandoffOptions()).resolves.toEqual([{ strategyId: "momentum", name: "动量" }]);
		expect(requestPath(capturedRequest(fetch.mock.calls))).toBe("/api/v1/strategies");
	});

	it("rejects an entry without a strategy identity", async () => {
		vi.stubGlobal(
			"fetch",
			fetchMock([
				{ strategy_id: "", name: "无名", spec_json: {}, version: 1, status: "draft", created_at: "", tags: [] },
			]),
		);

		await expect(fetchStrategyHandoffOptions()).rejects.toThrow("策略列表响应身份无效");
	});
});

describe("fetchStrategyVersionOptions", () => {
	const version = (overrides: Record<string, unknown> = {}) => ({
		strategy_id: "momentum",
		version: 3,
		parent_version: 2,
		spec_hash: "hash",
		state: "published",
		review_outcome: "approved",
		created_at: "2026-09-01T09:00:00Z",
		...overrides,
	});

	it("returns governance states for handoff eligibility", async () => {
		vi.stubGlobal("fetch", fetchMock([version(), version({ version: 4, state: "review", review_outcome: "pending" })]));

		const options = await fetchStrategyVersionOptions("momentum");
		expect(options).toHaveLength(2);
		expect(options[0]).toMatchObject({ version: 3, state: "published", reviewOutcome: "approved" });
	});

	it("rejects a version list from another strategy", async () => {
		vi.stubGlobal("fetch", fetchMock([version({ strategy_id: "other" })]));

		await expect(fetchStrategyVersionOptions("momentum")).rejects.toThrow("策略版本响应身份无效");
	});

	it("rejects duplicated version numbers", async () => {
		vi.stubGlobal("fetch", fetchMock([version(), version({ spec_hash: "hash-2" })]));

		await expect(fetchStrategyVersionOptions("momentum")).rejects.toThrow("策略版本响应存在重复版本号");
	});
});

describe("authorizeStrategyPaper", () => {
	const body = {
		actor: "operator",
		reason: "hand off",
		account_id: "paper-a",
		session_id: "session-a",
		intended_trade_date: "2026-09-02",
	};

	it("returns the durable authorization id", async () => {
		const fetch = fetchMock(
			{ strategy_id: "momentum", version: 3, authorization_id: "strategy:momentum:v3:paper:hash" },
			201,
		);
		vi.stubGlobal("fetch", fetch);

		await expect(authorizeStrategyPaper("momentum", 3, "key", body)).resolves.toBe("strategy:momentum:v3:paper:hash");
		expect(requestPath(capturedRequest(fetch.mock.calls))).toBe(
			"/api/v1/strategies/momentum/versions/3/paper-authorizations",
		);
	});

	it("rejects a receipt bound to another strategy or version", async () => {
		vi.stubGlobal(
			"fetch",
			fetchMock({ strategy_id: "other", version: 3, authorization_id: "strategy:other:v3:paper:hash" }, 201),
		);

		await expect(authorizeStrategyPaper("momentum", 3, "key", body)).rejects.toThrow("策略 Paper 授权响应身份不匹配");
	});
});

describe("handoffStrategyPaper", () => {
	const body = {
		authorization_id: "strategy:momentum:v3:paper:hash",
		account_id: "paper-a",
		session_id: "session-a",
		intended_trade_date: "2026-09-02",
	};

	it("returns the bound running session identity", async () => {
		const fetch = fetchMock(
			{
				status: "created",
				action: "start",
				session: {
					session_id: "session-a",
					account_id: "paper-a",
					strategy_id: "strategy:momentum:v3",
					trade_date: "2026-09-02",
					status: "running",
					revision: 1,
					created_at: "2026-09-02T09:00:00+08:00",
					updated_at: "2026-09-02T09:00:00+08:00",
					pause_reason: null,
				},
			},
			201,
		);
		vi.stubGlobal("fetch", fetch);

		await expect(handoffStrategyPaper("momentum", 3, "key", body)).resolves.toEqual({
			accountId: "paper-a",
			sessionId: "session-a",
			status: "created",
		});
		expect(requestPath(capturedRequest(fetch.mock.calls))).toBe(
			"/api/v1/strategies/momentum/versions/3/paper-handoffs",
		);
	});

	it("rejects a session bound to a different strategy version", async () => {
		vi.stubGlobal(
			"fetch",
			fetchMock(
				{
					status: "created",
					action: "start",
					session: {
						session_id: "session-a",
						account_id: "paper-a",
						strategy_id: "strategy:momentum:v2",
						trade_date: "2026-09-02",
						status: "running",
						revision: 1,
						created_at: "2026-09-02T09:00:00+08:00",
						updated_at: "2026-09-02T09:00:00+08:00",
						pause_reason: null,
					},
				},
				201,
			),
		);

		await expect(handoffStrategyPaper("momentum", 3, "key", body)).rejects.toThrow("策略 Paper 会话响应身份不匹配");
	});
});
