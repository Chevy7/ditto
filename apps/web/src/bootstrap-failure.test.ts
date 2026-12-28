import { describe, expect, it, vi } from "vitest";
import { CompatibilityError } from "./api/compatibility";
import { ApiError } from "./api/errors";
import { bootstrapFailure, renderBootstrapFailure, runBootstrap } from "./bootstrap-failure";

describe("bootstrap fail-closed diagnostics", () => {
	it.each([
		[
			"backend_compatibility",
			Object.assign(new Error("API request exceeded the 10000 ms timeout"), { name: "ApiTimeoutError" }),
			"BACKEND_TIMEOUT",
		],
		["backend_compatibility", new TypeError("Failed to fetch https://token@example.invalid"), "BACKEND_UNREACHABLE"],
		["backend_compatibility", new CompatibilityError("version mismatch", "api_version"), "API_CONTRACT_INCOMPATIBLE"],
	] as const)("classifies %s failures without exposing raw exception text", (stage, cause, code) => {
		const diagnostic = bootstrapFailure(stage, cause);

		expect(diagnostic).toEqual({
			schema: "ditto.bootstrap-diagnostic",
			schemaVersion: 1,
			stage,
			code,
		});
		expect(JSON.stringify(diagnostic)).not.toContain(cause.message);
	});

	it("renders one stable alert with a machine-readable, redacted diagnostic", () => {
		document.body.innerHTML = '<main id="root">sensitive previous content</main>';
		const reportError = vi.fn();
		Object.defineProperty(globalThis, "reportError", { configurable: true, value: reportError });

		renderBootstrapFailure(
			document.getElementById("root"),
			bootstrapFailure(
				"runtime_config",
				Object.assign(new Error("secret=do-not-render"), { name: "RuntimeConfigError" }),
			),
		);

		const alert = document.querySelector('[role="alert"]');
		expect(alert).toHaveTextContent("无法读取运行配置");
		expect(alert).toHaveAttribute("data-ditto-error-code", "RUNTIME_CONFIG_INVALID");
		expect(document.body).toHaveTextContent("ditto-runtime-config.json");
		expect(alert).toHaveAttribute(
			"data-ditto-bootstrap-diagnostic",
			JSON.stringify({
				schema: "ditto.bootstrap-diagnostic",
				schemaVersion: 1,
				stage: "runtime_config",
				code: "RUNTIME_CONFIG_INVALID",
			}),
		);
		expect(document.body).not.toHaveTextContent("secret=do-not-render");
		expect(reportError).not.toHaveBeenCalled();
	});
});

describe("startup separates verification from business data", () => {
	it("stays visible before scripts run", async () => {
		const { default: html } = await import("../index.html?raw");
		const initial = new DOMParser().parseFromString(html, "text/html");
		expect(initial.querySelector('#root [role="status"]')?.textContent).toContain("正在加载工作站");
	});
	it("reports an HTTP failure without rendering private server text", () => {
		const cause = new ApiError({
			status: 503,
			message: "paste secret",
			payload: { token: "secret" },
			requestId: "94a221c1-de65-4405-9e62-8266d6fa8d72",
		});
		expect(bootstrapFailure("backend_compatibility", cause).code).toBe("BACKEND_UNREACHABLE");
	});
});

it("shows the current stage throughout a delayed outage and starts only once after two retry clicks", async () => {
	vi.useFakeTimers();
	const root = document.createElement("main");
	document.body.replaceChildren(root);
	const mount = vi.fn();
	let attempts = 0;
	const check = vi.fn(async (stage: (next: "backend_compatibility") => void) => {
		stage("backend_compatibility");
		attempts++;
		await new Promise<void>((resolve) => setTimeout(resolve, 4500));
		if (attempts === 1)
			throw new ApiError({
				status: 503,
				message: "sensitive",
				payload: {},
				requestId: "94a221c1-de65-4405-9e62-8266d6fa8d72",
			});
		return { versionMismatch: false };
	});
	try {
		const first = runBootstrap(root, check, mount);
		for (const delay of [300, 700, 2000]) {
			await vi.advanceTimersByTimeAsync(delay);
			expect(root.querySelector('[role="status"]')).toHaveTextContent("正在核验本地服务");
			expect(mount).not.toHaveBeenCalled();
		}
		await vi.advanceTimersByTimeAsync(1500);
		await first;
		expect(root.querySelector('[role="alert"]')).toHaveTextContent("无法连接本地服务");
		expect(root).not.toHaveTextContent("sensitive");
		expect(root).toHaveTextContent("94a221c1-de65-4405-9e62-8266d6fa8d72");
		const button = root.querySelector<HTMLButtonElement>("[data-ditto-retry]");
		expect(button).not.toBeNull();
		button?.click();
		button?.click();
		await vi.advanceTimersByTimeAsync(4500);
		expect(check).toHaveBeenCalledTimes(2);
		expect(mount).toHaveBeenCalledTimes(1);
		button?.click();
		expect(check).toHaveBeenCalledTimes(2);
	} finally {
		vi.useRealTimers();
	}
});
it("never starts a live shell when the API major version is incompatible", async () => {
	const root = document.createElement("main");
	document.body.replaceChildren(root);
	const mount = vi.fn();
	await runBootstrap(
		root,
		async (stage) => {
			stage("backend_compatibility");
			throw new CompatibilityError("unrelated internal text", "api_version");
		},
		mount,
	);
	expect(root.querySelector('[role="alert"]')).toHaveTextContent("接口版本不兼容");
	expect(root.querySelector("[data-ditto-retry]")).toBeNull();
	expect(mount).not.toHaveBeenCalled();
});

it("shows an asynchronous root render error once even if the failed render reports readiness late", async () => {
	const root = document.createElement("main");
	document.body.replaceChildren(root);
	let report = (_error: unknown) => {};
	let late = () => {};
	const measured = vi.spyOn(performance, "measure");
	try {
		await runBootstrap(
			root,
			async () => ({ versionMismatch: false }),
			(ready, onUncaughtError) => {
				late = ready;
				report = onUncaughtError;
			},
		);
		report(new Error("private input"));
		late();
		expect(root.querySelector('[role="alert"]')).toHaveTextContent("工作站未能打开");
		expect(root).not.toHaveTextContent("private input");
		expect(root.querySelector("[data-ditto-retry]")).toBeNull();
		expect(measured).toHaveBeenLastCalledWith(
			"ditto.boot",
			expect.objectContaining({ detail: expect.objectContaining({ page: "failed", firstUsableMs: null }) }),
		);
	} finally {
		measured.mockRestore();
	}
});

it("retries a non-running status without treating a message as a version mismatch", () => {
	const status = new CompatibilityError(
		"API contract version is incompatible: not a version check",
		"service_not_ready",
	);
	expect(bootstrapFailure("backend_compatibility", status).code).toBe("BACKEND_COMPATIBILITY_FAILED");
	expect(bootstrapFailure("backend_compatibility", new CompatibilityError("invalid hash")).code).toBe(
		"RELEASE_COHORT_INCOMPATIBLE",
	);
});

it("reports an available shell with a refresh warning separately from a fully compatible start", async () => {
	const root = document.createElement("div");
	const measure = vi.spyOn(performance, "measure");
	try {
		await runBootstrap(
			root,
			async (stage, action) => {
				stage("backend_compatibility");
				action.beginAttempt()(200, null, null);
				return { versionMismatch: true };
			},
			(ready) => ready(),
		);
		expect(measure).toHaveBeenCalledWith(
			"ditto.boot",
			expect.objectContaining({
				detail: expect.objectContaining({
					business: "degraded",
					page: "usable",
					attempts: [expect.objectContaining({ status: 200 })],
				}),
			}),
		);
	} finally {
		measure.mockRestore();
	}
});
