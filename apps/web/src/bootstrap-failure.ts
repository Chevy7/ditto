import { CompatibilityError, type CompatibilityResult } from "./api/compatibility";
import { ApiError } from "./api/errors";
import { diagnosticText, PageAction } from "./api/operation-result";

export type BootstrapStage = "runtime_config" | "mock_runtime" | "backend_compatibility" | "application_render";

export type BootstrapFailureCode =
	| "RUNTIME_CONFIG_INVALID"
	| "MOCK_RUNTIME_FAILED"
	| "BACKEND_TIMEOUT"
	| "BACKEND_UNREACHABLE"
	| "API_CONTRACT_INCOMPATIBLE"
	| "RELEASE_COHORT_INCOMPATIBLE"
	| "BACKEND_COMPATIBILITY_FAILED"
	| "APPLICATION_RENDER_FAILED";

export type BootstrapDiagnostic = Readonly<{
	readonly schema: "ditto.bootstrap-diagnostic";
	readonly schemaVersion: 1;
	readonly stage: BootstrapStage;
	readonly code: BootstrapFailureCode;
}>;

function errorName(error: unknown): string {
	return error instanceof Error ? error.name : "";
}

function compatibilityCode(error: unknown): BootstrapFailureCode {
	if (errorName(error) === "ApiTimeoutError") return "BACKEND_TIMEOUT";
	if (error instanceof CompatibilityError) {
		if (error.reason === "api_version") return "API_CONTRACT_INCOMPATIBLE";
		if (error.reason === "service_not_ready") return "BACKEND_COMPATIBILITY_FAILED";
		return "RELEASE_COHORT_INCOMPATIBLE";
	}
	if ((error instanceof ApiError && error.status >= 500) || errorName(error) === "TypeError")
		return "BACKEND_UNREACHABLE";
	return "BACKEND_COMPATIBILITY_FAILED";
}

export function bootstrapFailure(stage: BootstrapStage, error: unknown): BootstrapDiagnostic {
	const code: BootstrapFailureCode =
		stage === "runtime_config"
			? "RUNTIME_CONFIG_INVALID"
			: stage === "mock_runtime"
				? "MOCK_RUNTIME_FAILED"
				: stage === "backend_compatibility"
					? compatibilityCode(error)
					: "APPLICATION_RENDER_FAILED";
	return Object.freeze({
		schema: "ditto.bootstrap-diagnostic",
		schemaVersion: 1,
		stage,
		code,
	});
}

const stageLabels: Record<BootstrapStage, string> = {
	runtime_config: "正在加载工作站",
	mock_runtime: "正在准备演示数据",
	backend_compatibility: "正在核验本地服务",
	application_render: "正在打开工作站",
};

const remedies: Record<BootstrapFailureCode, readonly [string, string]> = {
	RUNTIME_CONFIG_INVALID: [
		"无法读取运行配置",
		"请核对 ditto-runtime-config.json 是否可读，以及服务地址是否为本机地址。修复后重新加载。",
	],
	BACKEND_TIMEOUT: ["等待本地服务超时", "尚未核实服务状态。请确认本地服务正在运行，再重新连接。"],
	BACKEND_UNREACHABLE: ["无法连接本地服务", "暂时无法核验工作站。请确认服务已启动，稍后重新连接。"],
	API_CONTRACT_INCOMPATIBLE: ["接口版本不兼容", "请启动与当前页面配套的工作站服务，再刷新页面。"],
	RELEASE_COHORT_INCOMPATIBLE: ["无法确认工作站版本", "请核对本地服务与网页的构建版本，再刷新页面。"],
	BACKEND_COMPATIBILITY_FAILED: ["服务状态核验失败", "暂时无法确认接口可用。请检查本地服务状态，再重新核验。"],
	MOCK_RUNTIME_FAILED: ["演示数据未启动", "请核对本地演示配置后刷新。"],
	APPLICATION_RENDER_FAILED: ["工作站未能打开", "请复制诊断信息，核对本地构建后刷新。"],
};

function startPanel(stage: BootstrapStage) {
	const panel = document.createElement("main");
	panel.className = "ditto-start";
	panel.dataset["dittoStage"] = stage;
	const brand = document.createElement("strong");
	brand.textContent = "Ditto";
	panel.append(brand);
	return panel;
}

function renderProgress(root: HTMLElement, stage: BootstrapStage) {
	const panel = startPanel(stage);
	const status = document.createElement("p");
	status.setAttribute("role", "status");
	status.textContent = stageLabels[stage];
	panel.append(status);
	root.replaceChildren(panel);
}

function startDiagnostics(text: string) {
	const details = document.createElement("details");
	const summary = document.createElement("summary");
	summary.textContent = "查看诊断";
	const report = document.createElement("p");
	report.textContent = text;
	const copy = document.createElement("button");
	copy.type = "button";
	copy.textContent = "复制诊断";
	copy.onclick = async () => {
		try {
			await navigator.clipboard.writeText(text);
			copy.textContent = "已复制";
		} catch {
			copy.textContent = "请手动复制上方诊断";
		}
	};
	details.append(summary, report, copy);
	return details;
}

export function renderBootstrapFailure(
	root: HTMLElement | null,
	diagnostic: BootstrapDiagnostic,
	error?: unknown,
	retry?: () => void,
) {
	if (!root) return;
	const panel = startPanel(diagnostic.stage);
	const [title, hint] = remedies[diagnostic.code];
	const message = document.createElement("p");
	message.setAttribute("role", "alert");
	message.setAttribute("data-ditto-error-code", diagnostic.code);
	message.setAttribute("data-ditto-bootstrap-diagnostic", JSON.stringify(diagnostic));
	message.textContent = title;
	const help = document.createElement("p");
	help.textContent = hint;
	panel.append(message, help);
	if (
		retry &&
		["RUNTIME_CONFIG_INVALID", "BACKEND_UNREACHABLE", "BACKEND_TIMEOUT", "BACKEND_COMPATIBILITY_FAILED"].includes(
			diagnostic.code,
		)
	) {
		const button = document.createElement("button");
		button.type = "button";
		button.dataset["dittoRetry"] = "";
		button.textContent = diagnostic.stage === "runtime_config" ? "重新加载" : "重新连接";
		button.addEventListener("click", retry, { once: true });
		panel.append(button);
	}
	panel.append(startDiagnostics(diagnosticText("boot", error, diagnostic.code)));
	root.replaceChildren(panel);
}

type CheckStartup = (
	progress: (stage: BootstrapStage) => void,
	action: PageAction,
) => Promise<Pick<CompatibilityResult, "versionMismatch">>;
/** Retry verification only. Router and Query subscriptions start once, on the original location. */
export function runBootstrap(
	root: HTMLElement,
	verify: CheckStartup,
	mount: (ready: () => void, onUncaughtError: (error: unknown) => void) => void,
): Promise<void> {
	const action = new PageAction("boot");
	let mounted = false;
	let crashed = false;
	function renderCrashed(error: unknown) {
		if (crashed) return;
		crashed = true;
		renderBootstrapFailure(root, bootstrapFailure("application_render", error), error);
		action.visible("unknown", "failed");
	}
	async function start(): Promise<void> {
		let stage: BootstrapStage = "runtime_config";
		const progress = (next: BootstrapStage) => {
			stage = next;
			renderProgress(root, stage);
		};
		progress(stage);
		try {
			const result = await verify(progress, action);
			progress("application_render");
			mount(() => {
				if (mounted || crashed) return;
				mounted = true;
				action.visible(result.versionMismatch ? "degraded" : "ready", "usable");
			}, renderCrashed);
		} catch (error) {
			const diagnostic = bootstrapFailure(stage, error);
			if (diagnostic.stage === "application_render") return renderCrashed(error);
			renderBootstrapFailure(root, diagnostic, error, () => {
				action.retry("user");
				void start();
			});
			action.visible(diagnostic.code === "BACKEND_TIMEOUT" ? "timeout" : "rejected", "failed");
		}
	}
	return start();
}
