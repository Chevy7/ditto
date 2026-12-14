import { spawnSync } from "node:child_process";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "vitest";

const webRoot = fileURLToPath(new URL("..", import.meta.url));
const repoRoot = fileURLToPath(new URL("../../..", import.meta.url));
const dependencyCruiserBin = join(webRoot, "node_modules/dependency-cruiser/bin/dependency-cruiser.mjs");
const dependencyCruiserConfig = join(webRoot, "dependency-cruiser.config.mjs");
const nodeRuntime = join(repoRoot, "tooling/dev/node-runtime.mjs");

function cruiseFixture(root) {
	return spawnSync(
		"node",
		[
			"--import",
			nodeRuntime,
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
}

test("the real cruiser uses SWC and confines transport and rebuilt barrels while allowing errors and type contracts", async () => {
	const root = await mkdtemp(join(tmpdir(), "ditto-transport-boundary-"));
	const illegal = {
		"src/features/portfolio/components/direct.ts": 'export { apiClient } from "@/api/transport";',
		"src/features/portfolio/hooks/direct.ts": 'export { apiClient } from "../../../api/transport";',
		"src/workflows/example/direct.ts": 'export { apiClient } from "@/api";',
		"src/main.tsx": 'export { apiClient } from "./api/transport";',
	};
	const files = {
		"tsconfig.browser.json": JSON.stringify({ compilerOptions: { paths: { "@/*": ["./src/*"] } } }),
		"src/api/transport.ts": "export const apiClient = 1;",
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
	try {
		for (const [relative, content] of Object.entries(files)) {
			const target = join(root, relative);
			await mkdir(join(target, ".."), { recursive: true });
			await writeFile(target, content);
		}
		const rejected = cruiseFixture(root);
		expect(rejected.status, rejected.stderr).toBe(0);
		const report = JSON.parse(rejected.stdout);
		expect(report.summary.environment.transpilersFound.find((t) => t.name === "swc")?.available).toBe(true);
		expect(report.summary.totalCruised).toBeGreaterThan(0);
		expect(report.summary.violations.map(({ from, rule }) => [from, rule.name, rule.severity]).sort()).toEqual(
			Object.keys(illegal)
				.map((from) => [from, "core-api-client-surface-stays-in-transport-zones", "error"])
				.sort(),
		);
		for (const relative of Object.keys(illegal)) await rm(join(root, relative));
		const allowed = cruiseFixture(root);
		expect(allowed.status, allowed.stderr || allowed.stdout).toBe(0);
		expect(JSON.parse(allowed.stdout).summary.violations).toEqual([]);
	} finally {
		await rm(root, { recursive: true, force: true });
	}
});

test("SWC preserves import type edges in TSX and blocks generated schema imports outside transport zones", async () => {
	const root = await mkdtemp(join(tmpdir(), "ditto-schema-type-boundary-"));
	const illegalFile = "src/features/portfolio/components/illegal-schema-view.tsx";
	const files = {
		"tsconfig.browser.json": JSON.stringify({ compilerOptions: { paths: { "@/*": ["./src/*"] } } }),
		"src/api/generated/schema.d.ts": 'export interface paths { "/health": { get: unknown } }\n',
		"src/features/portfolio/api/allowed.ts":
			'import type { paths } from "@/api/generated/schema";\nexport type AllowedRoute = keyof paths;\n',
		[illegalFile]:
			'import type { paths } from "@/api/generated/schema";\nexport function IllegalView(_route: keyof paths) {\n\treturn <div />;\n}\n',
	};
	try {
		for (const [relative, content] of Object.entries(files)) {
			const target = join(root, relative);
			await mkdir(join(target, ".."), { recursive: true });
			await writeFile(target, content);
		}
		const rejected = cruiseFixture(root);
		expect(rejected.status, rejected.stderr).toBe(0);
		const report = JSON.parse(rejected.stdout);
		expect(report.summary.environment.transpilersFound.find((t) => t.name === "swc")?.available).toBe(true);
		expect(report.summary.violations.map(({ from, rule }) => [from, rule.name, rule.severity])).toEqual([
			[illegalFile, "generated-schema-imports-stay-in-transport-zones", "error"],
		]);

		await rm(join(root, illegalFile));
		const allowed = cruiseFixture(root);
		expect(allowed.status, allowed.stderr || allowed.stdout).toBe(0);
		expect(JSON.parse(allowed.stdout).summary.violations).toEqual([]);
	} finally {
		await rm(root, { recursive: true, force: true });
	}
});

test("run-dependency-cruise.mjs --related resolves TSX modules and @/* aliases to affected unit tests", () => {
	const result = spawnSync("bun", ["scripts/run-dependency-cruise.mjs", "--related", "src/components/ui/button.tsx"], {
		cwd: webRoot,
		encoding: "utf8",
	});
	expect(result.status, result.stderr).toBe(0);
	const related = result.stdout
		.trim()
		.split("\n")
		.filter(Boolean);
	expect(related).toContain("src/components/ui/button.test.tsx");
	expect(related.length).toBeGreaterThan(1);
	for (const testFile of related) {
		expect(testFile).toMatch(/\.(?:test\.tsx?|type-test\.ts)$/);
	}
});
