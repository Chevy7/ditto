import assert from "node:assert/strict";
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { describe, test } from "node:test";
import {
	findDoubleUnknownCasts,
	findInlineUseQueryCalls,
	findLeakedFeatureBarrelExports,
	findRawColorPrimitives,
	hasSprintCodenameFilename,
	isCanonicalTokenFile,
	runFrontendGates,
} from "../frontend_gates.mjs";

async function withFixtureWeb(files, fn) {
	const root = await mkdtemp(path.join(tmpdir(), "frontend-gates-"));
	try {
		await mkdir(path.join(root, "src"), { recursive: true });
		for (const [rel, body] of Object.entries(files)) {
			const tgt = path.join(root, rel);
			await mkdir(path.dirname(tgt), { recursive: true });
			await writeFile(tgt, body, "utf8");
		}
		await fn(root);
	} finally {
		await rm(root, { recursive: true, force: true });
	}
}

describe("frontend regex gates", () => {
	test("clean sources, token css, tests, dynamic imports and network zones pass", async () => {
		await withFixtureWeb(
			{
				"src/features/markets/view.tsx": 'export const V = () => <div className="bg-token-bg" />;\n',
				"src/components/ui/card.tsx": "export const C = 1;\n",
				"src/lib/oklch.ts": 'export const f = "oklch(0.62 0.012 253)";\nexport const r = (a) => `rgba(1, 2, 3, ${a})`;\n',
				"src/styles/design-tokens/tokens.css": ":root { --bg: #ffffff; }\n",
				"src/features/e/e.test.ts": 'export const c = "#ff0000";\nexport const w = window.fetch;\nexport type T = typeof import("@/api/transport");\n',
				"src/api/transport.ts": 'export const f = () => fetch("/x");\nexport const w = window.fetch;\nexport const u = f as unknown as () => void;\n',
				"src/mocks/handlers/mock-api.ts": 'export const w = globalThis["WebSocket"];\nexport const b = navigator.sendBeacon;\n',
				"src/lib/i/i.ts": "export const n = globalThis[dynamicName];\n",
				"src/lib/m/m.ts": 'export const c = globalThis["crypto"];\n',
				"src/lib/q/q.ts": '// window.fetch\n/* globalThis["WebSocket"] */\n// import("@/api/generated/schema").paths\nexport const ok = 1;\n',
				"src/features/lazy/lazy.tsx": 'export const l = () => import("@/components/data/treemap");\nexport const b = async () => import("@/mocks/browser");\n',
			},
			async (root) => assert.deepEqual(await runFrontendGates(root), []),
		);
	});

	test("violations reported and raw color / token file helpers enforced", async () => {
		await withFixtureWeb(
			{
				"src/lib/a.ts": "// @ts-expect-error\nexport const a = 1;\n",
				"src/features/b/b.ts": "export const u = import.meta.env.VITE_API_BASE_URL;\n",
				"src/features/c/c.ts": "export const s = navigator.sendBeacon;\n",
				"src/features/c2/c2.ts": 'export const s2 = navigator?.sendBeacon("/x", {});\n',
				"src/features/d/d.tsx": 'export const color = "#ff0000";\n',
				"src/features/e/e.ts": 'export const w = window.fetch("/x");\n',
				"src/lib/f/f.ts": 'export const s = globalThis["WebSocket"];\n',
				"src/components/g/g.ts": "export const h = self.EventSource;\n",
				"src/lib/h/h.ts": 'export const c = globalThis["fet" + "ch"]("/api");\n',
				"src/lib/j/j.ts": 'export const b = navigator["sendBeacon"]("/x", {});\n',
				"src/lib/k/k.ts": 'export const b = navigator["send" + "Beacon"]("/x", {});\n',
				"src/lib/n/n.ts": 'export const w = window?.fetch("/x");\n',
				"src/lib/o/o.ts": 'export const s = globalThis?.["WebSocket"];\n',
				"src/lib/p/p.ts": 'export const f = window[`fetch`]("/x");\n',
				"src/lib/r/r.ts": 'export const note = "use window.fetch only in src/api";\n',
				"src/features/s/s1.ts": 'export type L = import("@/api/generated/schema").paths;\n',
				"src/features/s/s5.ts": 'export type L = typeof import("@/api/transport");\n',
				"src/features/s/s8.ts": 'export type L<T> = Record<string, import("@/api/generated/schema", { with: { "resolution-mode": "import" } }).paths> & T;\n',
				"src/features/s/s10.tsx": 'export const V = () => <div />;\nexport type L = [import("@/api/generated/schema")];\n',
			},
			async (root) => {
				const errs = await runFrontendGates(root);
				const exp = [
					["a.ts", "suppression"], ["b.ts", "runtime config"], ["c.ts", "sendBeacon"], ["c2.ts", "sendBeacon"], ["d.tsx", "raw hex"],
					...["e.ts", "f.ts", "g.ts", "h.ts", "j.ts", "k.ts", "n.ts", "o.ts", "p.ts", "r.ts"].map((f) => [f, "qualified network global"]),
					...["s1.ts", "s5.ts", "s8.ts", "s10.tsx"].map((f) => [f, "inline import() type"]),
				];
				for (const [f, frag] of exp) assert.ok(errs.some((e) => e.includes(f) && e.includes(frag)), `${f}/${frag}`);
			},
		);
		const fs = findRawColorPrimitives("\n.a{color:#abc}\n.b{color:rgb(1 2 3)}\n.c{color:hsl(20 30% 40%)}\n.d{color:oklch(0.5 0.1 200)}\n", "src/x.css");
		assert.deepEqual(fs.map(({ syntax, line }) => [syntax, line]), [["hex", 2], ["rgb", 3], ["hsl", 4], ["oklch", 5]]);
		assert.deepEqual(findRawColorPrimitives("/* #fff oklch(1 0 0) */", "src/x.css"), []);
		assert.equal(findRawColorPrimitives('const c = "rgba(0, 0, 0, .2)";', "src/x.tsx").length, 1);
		assert.equal(isCanonicalTokenFile("src/styles/design-tokens/tokens-semantic.css"), true);
		assert.equal(isCanonicalTokenFile("src/styles/themes/light.css"), false);
		assert.equal(isCanonicalTokenFile("src/styles/globals.css"), false);
		assert.equal(hasSprintCodenameFilename("src/features/system/a3b-workflow.test.tsx"), true);
		assert.equal(hasSprintCodenameFilename("src/mocks/handlers/n3ab.ts"), true);
		assert.equal(hasSprintCodenameFilename("src/features/portfolio/risk-n4-sota.test.tsx"), true);
		assert.equal(hasSprintCodenameFilename("src/features/today/s2b-workbench.test.tsx"), true);
		assert.equal(hasSprintCodenameFilename("src/features/portfolio/risk-scenario-covariance.test.tsx"), false);
		assert.deepEqual(
			findLeakedFeatureBarrelExports(
				'export { type FooResponse, type BarRequest, FooPage } from "./api/foo";\nexport const BazResponse = 1;\nexport const { ObjResponse, a: AliasRequest } = x;\nexport const [ArrResponse] = y;\nexport * from "./api/baz";\nexport * as RawApi from "./api/raw";\n',
			),
			[
				"FooResponse",
				"BarRequest",
				"BazResponse",
				"ObjResponse",
				"AliasRequest",
				"ArrResponse",
				"* from ./api/baz",
				"* as RawApi from ./api/raw",
			],
		);
		await withFixtureWeb(
			{
				"src/features/demo/index.ts":
					'export { type DemoItemResponse, type CreateDemoRequest, DemoPage } from "./api/demo";\nexport const ExtraResponse = 1;\nexport * from "./api/raw";\n',
			},
			async (root) => {
				const errs = await runFrontendGates(root);
				assert.ok(errs.some((e) => e.includes("DemoItemResponse") && e.includes("wire DTO")));
				assert.ok(errs.some((e) => e.includes("CreateDemoRequest") && e.includes("wire DTO")));
				assert.ok(errs.some((e) => e.includes("ExtraResponse") && e.includes("wire DTO")));
				assert.ok(errs.some((e) => e.includes("* from ./api/raw") && e.includes("wire DTO")));
			},
		);
		assert.deepEqual(
			findInlineUseQueryCalls(
				[
					"// 中文注释",
					'import { useQuery as useRq, queryOptions as qo } from "@tanstack/react-query";',
					"useQuery(marketsQueries.overview());",
					"useQueries({ queries: ids.map((id) => backtestNavQueryOptions(id)) });",
					'useQuery({ queryKey: ["bad"], queryFn: f });',
					'useQueries({ queries: ids.map((id) => ({ queryKey: [id], queryFn: f })) });',
					'useQuery({ queryKey: ["sat"], queryFn: f } satisfies UseQueryOptions);',
					'useQuery(({ queryKey: ["as"], queryFn: f } as const));',
					'useRq({ queryKey: ["alias"], queryFn: f });',
					'qo({ queryKey: ["inline-qo"], queryFn: f });',
					'useInfiniteQuery({ queryKey: ["inf"], queryFn: f, initialPageParam: 0, getNextPageParam: () => undefined });',
					'queryClient.fetchQuery({ queryKey: ["fetch"], queryFn: f });',
					'const localOpts = { queryKey: ["var"], queryFn: f };',
					"useQuery(localOpts);",
					'const queries = ids.map((id) => ({ queryKey: [id], queryFn: f }));',
					"useQueries({ queries });",
				].join("\n"),
			),
			[
				{ line: 5, hook: "useQuery" },
				{ line: 6, hook: "useQueries" },
				{ line: 7, hook: "useQuery" },
				{ line: 8, hook: "useQuery" },
				{ line: 9, hook: "useQuery" },
				{ line: 10, hook: "queryOptions" },
				{ line: 11, hook: "useInfiniteQuery" },
				{ line: 12, hook: "fetchQuery" },
				{ line: 14, hook: "useQuery" },
				{ line: 15, hook: "useQueries" },
			],
		);
		assert.deepEqual(
			findInlineUseQueryCalls(
				'export const q = () => queryOptions({ queryKey: ["ok"], queryFn: f });\nexport const badHook = () => useQuery(q());\n',
				".ts",
				{ inQueryFactoryModule: true },
			),
			[{ line: 2, hook: "useQuery" }],
		);
		await withFixtureWeb(
			{
				"src/features/markets/queries/markets-queries.ts":
					'export const q = () => queryOptions({ queryKey: ["ok"], queryFn: f });\n',
				"src/features/portfolio/accounts/queries/accounts-queries.ts":
					'export const aq = () => queryOptions({ queryKey: ["acct"], queryFn: f });\n',
				"src/features/markets/ok-view.tsx":
					"export const Ok = () => { useQuery(q()); useQueries({ queries: ids.map(q) }); return <div />; };\n",
				"src/features/markets/view.test.tsx":
					'export const T = () => { useQuery({ queryKey: ["test"], queryFn: f }); return <div />; };\n',
				"src/features/markets/bad-view.tsx":
					'export const Bad = () => { useQuery({ queryKey: ["bad"], queryFn: f }); return <div />; };\n',
				"src/features/markets/queries/bad-queries.ts":
					'export const useBadInsideQueries = () => useQuery({ queryKey: ["bad"], queryFn: f });\n',
			},
			async (root) => {
				const errs = await runFrontendGates(root);
				assert.equal(errs.length, 2, JSON.stringify(errs));
				assert.ok(errs.some((e) => e.includes("bad-view.tsx:1:") && e.includes("queryOptions() factory")));
				assert.ok(errs.some((e) => e.includes("bad-queries.ts:1:") && e.includes("forbidden inside queries/")));
			},
		);
		assert.deepEqual(
			findDoubleUnknownCasts(
				[
					"const a = (raw as unknown) as Foo;",
					"const b = raw as (unknown) as Foo;",
					"const c = raw as (unknown | string) as Foo;",
					"const d = (raw as unknown satisfies unknown) as Foo;",
					"const ok = raw as Foo;",
				].join("\n"),
			),
			[1, 2, 3, 4],
		);
		await withFixtureWeb(
			{
				"src/features/portfolio/api/bad-cast.ts": "export const x = ({} as unknown as { id: string });\n",
			},
			async (root) => {
				const errs = await runFrontendGates(root);
				assert.ok(errs.some((e) => e.includes("bad-cast.ts:1:") && e.includes("as unknown as")));
			},
		);
	});
});
