import { describe, expect, test } from "bun:test";
import { mkdtemp, mkdir, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";

import { runFrontendGates } from "../frontend_gates.mjs";

async function fixtureWeb(files) {
	const webRoot = await mkdtemp(path.join(tmpdir(), "frontend-gates-"));
	await mkdir(path.join(webRoot, "src"), { recursive: true });
	for (const [relative, content] of Object.entries(files)) {
		const target = path.join(webRoot, relative);
		await mkdir(path.dirname(target), { recursive: true });
		await writeFile(target, content, "utf8");
	}
	return webRoot;
}

describe("frontend regex gates", () => {
	test("clean sources pass", async () => {
		const root = await fixtureWeb({
			"src/features/markets/view.tsx": "export const V = () => <div className=\"bg-token-bg\" />;\n",
			"src/components/ui/card.tsx": "export const C = 1;\n",
		});
		expect(await runFrontendGates(root)).toEqual([]);
	});

	test("the sanctioned oklch converter may parse and emit raw color syntax", async () => {
		const root = await fixtureWeb({
			"src/lib/oklch.ts": 'export const fallback = "oklch(0.62 0.012 253)";\nexport const rgba = (a) => `rgba(1, 2, 3, ${a})`;\n',
		});
		expect(await runFrontendGates(root)).toEqual([]);
	});

	test("suppression, vite base url, sendBeacon, qualified network access and raw colors are reported", async () => {
		const root = await fixtureWeb({
			"src/lib/a.ts": "// @ts-expect-error\nexport const a = 1;\n",
			"src/features/b/b.ts": "export const u = import.meta.env.VITE_API_BASE_URL;\n",
			"src/features/c/c.ts": "export const s = navigator.sendBeacon;\n",
			"src/features/c2/c2.ts": "export const s2 = navigator?.sendBeacon(\"/x\", {});\n",
			"src/features/d/d.tsx": "export const color = \"#ff0000\";\n",
			"src/features/e/e.ts": "export const w = window.fetch(\"/x\");\n",
			"src/lib/f/f.ts": "export const s = globalThis[\"WebSocket\"];\n",
			"src/components/g/g.ts": "export const h = self.EventSource;\n",
			"src/lib/h/h.ts": "export const c = globalThis[\"fet\" + \"ch\"](\"/api\");\n",
			"src/lib/j/j.ts": "export const b = navigator[\"sendBeacon\"](\"/x\", {});\n",
			"src/lib/k/k.ts": "export const b = navigator[\"send\" + \"Beacon\"](\"/x\", {});\n",
			"src/lib/n/n.ts": "export const w = window?.fetch(\"/x\");\n",
			"src/lib/o/o.ts": "export const s = globalThis?.[\"WebSocket\"];\n",
			"src/lib/p/p.ts": "export const f = window[`fetch`](\"/x\");\n",
			"src/lib/r/r.ts": "export const note = \"use window.fetch only in src/api\";\n",
			"src/features/s/s1.ts": "export type Leaked = import(\"@/api/generated/schema\").paths;\n",
			"src/features/s/s2.ts": "export type Leaked = Partial<import(\"@/api/generated/schema\").paths>;\n",
			"src/features/s/s3.ts": "export type Leaked = import(\"@/api/generated/schema\")[\"paths\"];\n",
			"src/features/s/s4.ts": "export type Leaked = import(\"@/api/generated/schema\");\n",
			"src/features/s/s5.ts": "export type Leaked = typeof import(\"@/api/transport\");\n",
			"src/features/s/s6.ts": "export type Leaked = (import(\"@/api/generated/schema\"))[\"paths\"];\n",
			"src/features/s/s7.ts": "export type Leaked = keyof import(\"@/api/generated/schema\");\n",
			"src/features/s/s8.ts": "export type Leaked<T> = Record<string, import(\"@/api/generated/schema\", { with: { \"resolution-mode\": \"import\" } }).paths> & T;\n",
			"src/features/s/s9.ts": "export type Leaked = typeof/* */import(\"@/api/generated/schema\").paths;\n",
			"src/features/s/s10.tsx": "export const V = () => <div />;\nexport type Leaked = [import(\"@/api/generated/schema\")];\n",
		});
		const errors = await runFrontendGates(root);
		expect(errors.some((error) => error.includes("a.ts") && error.includes("suppression"))).toBe(true);
		expect(errors.some((error) => error.includes("b.ts") && error.includes("runtime config"))).toBe(true);
		expect(errors.some((error) => error.includes("c.ts") && error.includes("sendBeacon"))).toBe(true);
		expect(errors.some((error) => error.includes("c2.ts") && error.includes("sendBeacon"))).toBe(true);
		expect(errors.some((error) => error.includes("d.tsx") && error.includes("raw hex"))).toBe(true);
		expect(errors.some((error) => error.includes("e.ts") && error.includes("qualified network global"))).toBe(
			true,
		);
		expect(errors.some((error) => error.includes("f.ts") && error.includes("qualified network global"))).toBe(
			true,
		);
		expect(errors.some((error) => error.includes("g.ts") && error.includes("qualified network global"))).toBe(
			true,
		);
		expect(errors.some((error) => error.includes("h.ts") && error.includes("qualified network global"))).toBe(
			true,
		);
		expect(errors.some((error) => error.includes("j.ts") && error.includes("qualified network global"))).toBe(
			true,
		);
		expect(errors.some((error) => error.includes("k.ts") && error.includes("qualified network global"))).toBe(
			true,
		);
		expect(errors.some((error) => error.includes("n.ts") && error.includes("qualified network global"))).toBe(
			true,
		);
		expect(errors.some((error) => error.includes("o.ts") && error.includes("qualified network global"))).toBe(
			true,
		);
		expect(errors.some((error) => error.includes("p.ts") && error.includes("qualified network global"))).toBe(
			true,
		);
		// Fail-closed by design: prose inside string literals keeps quoted computed keys
		// visible, so it is reported and resolved by rewording.
		expect(errors.some((error) => error.includes("r.ts") && error.includes("qualified network global"))).toBe(
			true,
		);
		for (const file of ["s1.ts", "s2.ts", "s3.ts", "s4.ts", "s5.ts", "s6.ts", "s7.ts", "s8.ts", "s9.ts", "s10.tsx"]) {
			expect(errors.some((error) => error.includes(file) && error.includes("inline import() type"))).toBe(true);
		}
	});

	test("canonical token css, tests and network capability zones are exempt", async () => {
		const root = await fixtureWeb({
			"src/styles/design-tokens/tokens.css": ":root { --bg: #ffffff; }\n",
			"src/features/e/e.test.ts":
				"export const color = \"#ff0000\";\nexport const w = window.fetch;\nexport type T = typeof import(\"@/api/transport\");\n",
			"src/api/transport.ts": "export const f = () => fetch(\"/x\");\nexport const w = window.fetch;\n",
			"src/mocks/handlers/mock-api.ts": "export const w = globalThis[\"WebSocket\"];\nexport const b = navigator.sendBeacon;\n",
			"src/lib/i/i.ts": "export const n = globalThis[dynamicName];\n",
			"src/lib/m/m.ts": "export const c = globalThis[\"crypto\"];\n",
			"src/lib/q/q.ts": "// window.fetch is restricted to src/api\n// navigator.sendBeacon belongs to transport\n/* globalThis[\"WebSocket\"] docs */\n// import(\"@/api/generated/schema\").paths\nexport const fine = 1;\n",
			"src/features/lazy/lazy.tsx":
				"export const load = () => import(\"@/components/data/treemap\").then((m) => m.default);\nexport const loaders = { chart: import(\"@/components/data/treemap\").then((m) => m.default) };\nexport const pick = (ok: boolean, fallback: unknown) => (ok ? fallback : import(\"@/components/data/treemap\"));\nexport const gated = (ok: boolean, cached: unknown) => (ok && import(\"@/components/data/treemap\")) || cached || import(\"@/components/data/treemap\");\nexport async function boot() { return await import(\"@/mocks/browser\"); }\n",
		});
		expect(await runFrontendGates(root)).toEqual([]);
	});
});
