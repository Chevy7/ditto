import { spawnSync } from "node:child_process";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { expect, test } from "vitest";

const webRoot = fileURLToPath(new URL("..", import.meta.url));
const repoRoot = fileURLToPath(new URL("../../..", import.meta.url));
const dependencyCruiserBin = join(webRoot, "node_modules/dependency-cruiser/bin/dependency-cruiser.mjs");
const dependencyCruiserConfig = join(webRoot, "dependency-cruiser.config.mjs");
const nodeRuntimeUrl = pathToFileURL(join(repoRoot, "tooling/dev/node-runtime.mjs")).href;
const swcLoaderUrl = pathToFileURL(join(webRoot, "scripts/dependency-cruiser-swc-loader.mjs")).href;

const dependencyCruiserTestTimeoutMs = 30_000;

function cruiseFixture(root) {
	const result = spawnSync(
		"node",
		[
			"--import",
			nodeRuntimeUrl,
			"--import",
			swcLoaderUrl,
			dependencyCruiserBin,
			"--config",
			dependencyCruiserConfig,
			"--output-type",
			"json",
			"src",
		],
		{
			cwd: root,
			encoding: "utf8",
			env: { ...process.env, NODE_PATH: join(webRoot, "node_modules") },
		},
	);
	expect(result.status, result.stderr || result.stdout).toBe(0);
	const report = JSON.parse(result.stdout);
	const swc = report.summary.environment.transpilersFound.find((transpiler) => transpiler.name === "swc");
	expect(swc?.available).toBe(true);
	expect(swc?.currentVersion).toMatch(/^@swc\/core@/);
	expect(report.summary.environment.issues ?? []).toEqual([]);
	expect(report.summary.totalCruised).toBeGreaterThan(0);
	return report;
}

async function withCruisedFixture(prefix, files, callback) {
	const root = await mkdtemp(join(tmpdir(), prefix));
	try {
		for (const [relative, content] of Object.entries(files)) {
			const target = join(root, relative);
			await mkdir(join(target, ".."), { recursive: true });
			await writeFile(target, content);
		}
		await callback(root);
	} finally {
		await rm(root, { recursive: true, force: true });
	}
}

test(
	"the real cruiser loads SWC and confines transport and rebuilt barrels while allowing errors and type contracts",
	async () => {
		const illegal = {
			"src/features/portfolio/components/direct.ts": 'export { apiClient } from "@/api/transport";',
			"src/features/portfolio/components/reexport-type.tsx": 'export type { ApiClient } from "@/api/transport";',
			"src/features/portfolio/hooks/direct.ts": 'export { apiClient } from "../../../api/transport";',
			"src/workflows/example/direct.ts": 'export { apiClient } from "@/api";',
			"src/main.tsx": 'export { apiClient } from "./api/transport";',
		};
		const files = {
			"tsconfig.browser.json": JSON.stringify({ compilerOptions: { paths: { "@/*": ["./src/*"] } } }),
			"src/api/transport.ts": "export type ApiClient = { id: number };\nexport const apiClient = 1;",
			"src/api/index.ts": 'export { apiClient } from "./transport";',
			"src/api/errors.ts": "export class ApiError extends Error {}",
			"src/api/market-contract.ts": "export type Market = { id: string };",
			"src/api/bootstrap.ts": 'export { apiClient } from "./transport";',
			"src/features/portfolio/api/allowed.ts": 'export { apiClient } from "@/api/transport";',
			"src/features/portfolio/components/allowed.ts":
				'export { ApiError } from "@/api/errors"; export type { Market } from "@/api/market-contract";',
			"src/workflows/example/allowed.ts": 'export { ApiError } from "@/api/errors";',
			"src/features/portfolio/components/allowed.test.ts": 'export { apiClient } from "@/api/transport";',
			...illegal,
		};
		await withCruisedFixture("ditto-transport-boundary-", files, async (root) => {
			const rejected = cruiseFixture(root);
			expect(rejected.summary.violations.map(({ from, rule }) => [from, rule.name, rule.severity]).sort()).toEqual(
				Object.keys(illegal)
					.map((from) => [from, "core-api-client-surface-stays-in-transport-zones", "error"])
					.sort(),
			);
			for (const relative of Object.keys(illegal)) await rm(join(root, relative));
			const allowed = cruiseFixture(root);
			expect(allowed.summary.violations).toEqual([]);
		});
	},
	dependencyCruiserTestTimeoutMs,
);

test(
	"SWC preserves import type and export type edges in TS/TSX and blocks generated schema imports outside transport zones",
	async () => {
		const illegalImportType = "src/features/portfolio/components/illegal-schema-view.tsx";
		const illegalExportType = "src/features/portfolio/components/illegal-schema-reexport.tsx";
		const files = {
			"tsconfig.browser.json": JSON.stringify({ compilerOptions: { paths: { "@/*": ["./src/*"] } } }),
			"src/api/generated/schema.d.ts": 'export interface paths { "/health": { get: unknown } }\n',
			"src/features/portfolio/api/allowed.ts":
				'import type { paths } from "@/api/generated/schema";\nexport type AllowedRoute = keyof paths;\n',
			[illegalImportType]:
				'import type { paths } from "@/api/generated/schema";\nexport function IllegalView(_route: keyof paths) {\n\treturn <div />;\n}\n',
			[illegalExportType]: 'export type { paths } from "@/api/generated/schema";\n',
		};
		await withCruisedFixture("ditto-schema-type-boundary-", files, async (root) => {
			const rejected = cruiseFixture(root);
			expect(rejected.summary.violations.map(({ from, rule }) => [from, rule.name, rule.severity]).sort()).toEqual([
				[illegalExportType, "generated-schema-imports-stay-in-transport-zones", "error"],
				[illegalImportType, "generated-schema-imports-stay-in-transport-zones", "error"],
			]);

			await rm(join(root, illegalImportType));
			await rm(join(root, illegalExportType));
			const allowed = cruiseFixture(root);
			expect(allowed.summary.violations).toEqual([]);
		});
	},
	dependencyCruiserTestTimeoutMs,
);

test(
	"run-dependency-cruise.mjs --related resolves TSX @/* aliases and escalates export-type chains reaching setupFiles",
	() => {
		const buttonResult = spawnSync(
			"bun",
			["scripts/run-dependency-cruise.mjs", "--related", "src/components/ui/button.tsx"],
			{
				cwd: webRoot,
				encoding: "utf8",
			},
		);
		expect(buttonResult.status, buttonResult.stderr).toBe(0);
		const related = buttonResult.stdout.trim().split("\n").filter(Boolean);
		expect(related).toContain("src/components/ui/button.test.tsx");
		// decision-banner.tsx imports "@/components/ui/button" via the @/* alias, proving alias traversal.
		expect(related).toContain("src/components/domain/decision-banner/decision-banner.test.tsx");
		for (const testFile of related) {
			expect(testFile).toMatch(/\.(?:test\.tsx?|type-test\.ts)$/);
		}

		// src/types/portfolio.ts is re-exported via `export type *` from src/types/index.ts,
		// which reaches vitest setupFiles and must fail-closed with exit code 3.
		const setupReachResult = spawnSync(
			"bun",
			["scripts/run-dependency-cruise.mjs", "--related", "src/types/portfolio.ts"],
			{
				cwd: webRoot,
				encoding: "utf8",
			},
		);
		expect(setupReachResult.status, setupReachResult.stdout).toBe(3);
		expect(setupReachResult.stderr).toContain("setupFiles");
	},
	dependencyCruiserTestTimeoutMs,
);
