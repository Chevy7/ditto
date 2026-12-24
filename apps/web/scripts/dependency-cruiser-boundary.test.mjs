import { spawnSync } from "node:child_process";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "vitest";
import { parseVitestSetupFiles, validateCruiseResult } from "./related-unit-tests.mjs";

const webRoot = fileURLToPath(new URL("..", import.meta.url));
const dependencyCruiserBin = join(webRoot, "node_modules/dependency-cruiser/bin/dependency-cruiser.mjs");
const dependencyCruiserConfig = join(webRoot, "dependency-cruiser.config.mjs");

const dependencyCruiserTestTimeoutMs = 30_000;

function cruiseFixture(root) {
	const result = spawnSync(
		"node",
		[dependencyCruiserBin, "--config", dependencyCruiserConfig, "--output-type", "json", "src"],
		{
			cwd: root,
			encoding: "utf8",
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
	"related-unit-tests.mjs --related resolves TSX @/* aliases and escalates export-type chains reaching setupFiles",
	() => {
		const buttonResult = spawnSync(
			"node",
			["scripts/related-unit-tests.mjs", "--related", "src/components/ui/button.tsx"],
			{
				cwd: webRoot,
				encoding: "utf8",
			},
		);
		expect(buttonResult.status, buttonResult.stderr).toBe(0);
		const related = buttonResult.stdout.trim().split("\n").filter(Boolean);
		expect(related).toContain("src/components/ui/button.test.tsx");
		// page-action-overlay.tsx imports "@/components/ui/button" via the @/* alias, proving alias traversal.
		expect(related).toContain("src/components/domain/page-action-overlay.test.tsx");
		for (const testFile of related) {
			expect(testFile).toMatch(/\.(?:test\.tsx?|type-test\.ts)$/);
		}

		// src/api/runtime-config.ts is imported by src/test/setup-base.ts,
		// which reaches vitest setupFiles and must fail-closed with exit code 3.
		const setupReachResult = spawnSync(
			"node",
			["scripts/related-unit-tests.mjs", "--related", "src/api/runtime-config.ts"],
			{
				cwd: webRoot,
				encoding: "utf8",
			},
		);
		expect(setupReachResult.status, setupReachResult.stdout).toBe(3);
		expect(setupReachResult.stderr).toContain("setupFiles");

		// src/mocks/handlers/workbench-fixtures.ts is opt-in via src/test/setup-msw.ts
		// (not global setupFiles), so it narrows to MSW-consuming tests only.
		const mswReachResult = spawnSync(
			"node",
			["scripts/related-unit-tests.mjs", "--related", "src/mocks/handlers/workbench-fixtures.ts"],
			{
				cwd: webRoot,
				encoding: "utf8",
			},
		);
		expect(mswReachResult.status, mswReachResult.stderr).toBe(0);
		const mswRelated = mswReachResult.stdout.trim().split("\n").filter(Boolean);
		expect(mswRelated).toContain("src/mocks/fail-closed.test.ts");
		expect(mswRelated).not.toContain("src/lib/quant-decimal.test.ts");
	},
	dependencyCruiserTestTimeoutMs,
);

test(
	"deps:check fails closed on missing SWC or zero cruised modules and passes on real repo",
	() => {
		expect(
			validateCruiseResult({
				summary: { totalCruised: 0, violations: [], environment: { transpilersFound: [], issues: [] } },
			}).ok,
		).toBe(false);
		expect(
			validateCruiseResult({
				summary: {
					totalCruised: 5,
					violations: [],
					environment: { transpilersFound: [{ name: "swc", available: false }], issues: [] },
				},
			}).ok,
		).toBe(false);
		expect(
			validateCruiseResult({
				summary: {
					totalCruised: 5,
					violations: [],
					environment: {
						transpilersFound: [{ name: "swc", available: true, currentVersion: "@swc/core@1.15.27" }],
						issues: [{ message: "missing-swc-transpiler" }],
					},
				},
			}).ok,
		).toBe(false);
		const check = spawnSync("node", ["scripts/related-unit-tests.mjs", "--check"], {
			cwd: webRoot,
			encoding: "utf8",
		});
		expect(check.status, check.stderr).toBe(0);
		expect(check.stdout).toContain("@swc/core@");
	},
	dependencyCruiserTestTimeoutMs,
);

test(
	"biome synthetic fault probe rejects explicit any with --error-on-warnings",
	async () => {
		const biomeBin = join(webRoot, "node_modules/.bin/biome");
		const biomeConfig = await readFile(join(webRoot, "biome.json"), "utf8");
		await withCruisedFixture(
			"ditto-biome-probe-",
			{
				"biome.json": biomeConfig,
				"src/probe.ts": "export const badAny: any = 1;\n",
			},
			async (root) => {
				const res = spawnSync(biomeBin, ["check", "--vcs-enabled=false", "--error-on-warnings", "src/probe.ts"], {
					cwd: root,
					encoding: "utf8",
				});
				expect(res.status).not.toBe(0);
				expect(`${res.stdout}${res.stderr}`).toContain("noExplicitAny");
			},
		);
	},
	dependencyCruiserTestTimeoutMs,
);

test(
	"dependency-cruiser confines src/mocks/server.ts imports to src/test/setup-msw.ts and parseVitestSetupFiles fails closed on mixed dynamic setupFiles",
	async () => {
		const files = {
			"tsconfig.browser.json": JSON.stringify({ compilerOptions: { paths: { "@/*": ["./src/*"] } } }),
			"src/mocks/server.ts": "export const server = {};\n",
			"src/test/setup-msw.ts": 'export { server } from "@/mocks/server";\n',
			"src/features/today/alias-bypass.test.ts": 'export { server } from "@/mocks/server";\n',
			"src/features/today/rel-bypass.test.ts": 'export { server } from "../../mocks/server";\n',
		};
		await withCruisedFixture("ditto-msw-boundary-", files, async (root) => {
			const rejected = cruiseFixture(root);
			expect(rejected.summary.violations.map(({ from, rule }) => [from, rule.name, rule.severity]).sort()).toEqual([
				["src/features/today/alias-bypass.test.ts", "msw-node-server-only-through-setup-msw", "error"],
				["src/features/today/rel-bypass.test.ts", "msw-node-server-only-through-setup-msw", "error"],
			]);
			await rm(join(root, "src/features/today/alias-bypass.test.ts"));
			await rm(join(root, "src/features/today/rel-bypass.test.ts"));
			const allowed = cruiseFixture(root);
			expect(allowed.summary.violations).toEqual([]);
		});

		expect(parseVitestSetupFiles('setupFiles: ["./src/test/setup-base.ts"], setupFiles: dynamicList')).toBeNull();
		expect(parseVitestSetupFiles('setupFiles: ["./src/test/setup-base.ts", "./src/test/setup-dom.ts"]')).toEqual([
			"src/test/setup-base.ts",
			"src/test/setup-dom.ts",
		]);
	},
	dependencyCruiserTestTimeoutMs,
);
