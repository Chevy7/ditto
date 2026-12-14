import { realpathSync } from "node:fs";
import { createRequire, registerHooks } from "node:module";
import { pathToFileURL } from "node:url";

// Under Bun's isolated node_modules linker, dependency-cruiser lives outside
// apps/web/node_modules so its ESM `import("@swc/core")` ignores NODE_PATH.
// Pre-resolve the exact @swc/core entrypoints from apps/web before registering
// the hook so both ESM imports and CJS requires load the same realpath.
const webRequire = createRequire(new URL("../package.json", import.meta.url));
const swcEntries = new Map(
	["@swc/core", "@swc/core/Visitor.js", "@swc/core/package.json"].map((specifier) => [
		specifier,
		pathToFileURL(realpathSync(webRequire.resolve(specifier))).href,
	]),
);

registerHooks({
	resolve(specifier, context, nextResolve) {
		const target = swcEntries.get(specifier);
		if (target !== undefined) {
			return { shortCircuit: true, url: target };
		}
		return nextResolve(specifier, context);
	},
});
