import { expect, test } from "vitest";
import { parseVitestSetupFiles, relatedUnitTests } from "./related-unit-tests.mjs";

const modules = [
	{
		source: "src/lib/value.ts",
		dependents: ["src/lib/copy.ts", "src/lib/value.test.ts", "src/lib/value.type-test.ts"],
	},
	{ source: "src/lib/copy.ts", dependents: ["src/page.tsx"] },
	{ source: "src/page.tsx", dependents: ["src/page.test.tsx", "src/main.tsx"] },
	{ source: "src/lib/value.test.ts", dependents: [] },
	{ source: "src/lib/value.type-test.ts", dependents: [] },
	{ source: "src/page.test.tsx", dependents: [] },
	{ source: "src/main.tsx", dependents: [] },
	{ source: "src/mocks/server.ts", dependents: ["src/test/setup.ts", "src/page.test.tsx"] },
	{ source: "src/test/setup.ts", dependents: [] },
];

test("every test that imports the change, however indirectly, is related", () => {
	expect(relatedUnitTests(modules, ["src/lib/value.ts"])).toEqual([
		"src/lib/value.test.ts",
		"src/lib/value.type-test.ts",
		"src/page.test.tsx",
	]);
	expect(relatedUnitTests(modules, ["src/main.tsx"])).toEqual([]);
	expect(relatedUnitTests(modules, ["src/lib/value.test.ts"])).toEqual(["src/lib/value.test.ts"]);
	expect(relatedUnitTests(modules, ["src/lib/value.type-test.ts"])).toEqual(["src/lib/value.type-test.ts"]);
});

test("a file outside the graph cannot be scoped", () => {
	expect(relatedUnitTests(modules, ["src/page.tsx", "src/styles/unknown.css"])).toBeNull();
});

test("changing or reaching a vitest setupFile escalates to the full suite", () => {
	expect(relatedUnitTests(modules, ["src/test/setup.ts"], ["src/test/setup.ts"])).toBeNull();
	expect(relatedUnitTests(modules, ["src/mocks/server.ts"], ["src/test/setup.ts"])).toBeNull();
	expect(relatedUnitTests(modules, ["src/lib/value.ts"], ["src/test/setup.ts"])).toEqual([
		"src/lib/value.test.ts",
		"src/lib/value.type-test.ts",
		"src/page.test.tsx",
	]);
});

test("parseVitestSetupFiles reads literal arrays and fails closed on dynamic forms", () => {
	expect(parseVitestSetupFiles('setupFiles: ["./src/test/setup.ts"],')).toEqual(["src/test/setup.ts"]);
	expect(parseVitestSetupFiles("setupFiles: [dynamicSetup],")).toBeNull();
	expect(parseVitestSetupFiles("setupFiles: setupList,")).toBeNull();
	expect(parseVitestSetupFiles("environment: 'jsdom'")).toEqual([]);
});
