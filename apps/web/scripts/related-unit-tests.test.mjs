import { expect, test } from "vitest";
import { relatedUnitTests } from "./related-unit-tests.mjs";

const modules = [
	{ source: "src/lib/value.ts", dependents: ["src/lib/copy.ts", "src/lib/value.test.ts"] },
	{ source: "src/lib/copy.ts", dependents: ["src/page.tsx"] },
	{ source: "src/page.tsx", dependents: ["src/page.test.tsx", "src/main.tsx"] },
	{ source: "src/lib/value.test.ts", dependents: [] },
	{ source: "src/page.test.tsx", dependents: [] },
	{ source: "src/main.tsx", dependents: [] },
];

test("every test that imports the change, however indirectly, is related", () => {
	expect(relatedUnitTests(modules, ["src/lib/value.ts"])).toEqual(["src/lib/value.test.ts", "src/page.test.tsx"]);
	expect(relatedUnitTests(modules, ["src/main.tsx"])).toEqual([]);
});

test("a file outside the graph cannot be scoped", () => {
	expect(relatedUnitTests(modules, ["src/page.tsx", "src/styles/unknown.css"])).toBeNull();
});
