import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

// Bridge openapi-typescript@7.13.0 (which imports the TS 6 JS Compiler API)
// while the repository runs native TypeScript 7.0 (`tsgo`).
const typescript6Path = fileURLToPath(
	new URL("../../node_modules/@typescript/typescript6/lib/typescript.js", import.meta.url),
);

registerHooks({
	resolve(specifier, context, nextResolve) {
		if (specifier === "typescript") {
			return nextResolve(typescript6Path, context);
		}
		return nextResolve(specifier, context);
	},
});
