import { realpathSync } from "node:fs";
import { registerHooks } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";

// Bridge openapi-typescript@7.13.0 (which imports the TS 6 JS Compiler API)
// while the repository runs native TypeScript 7.0 (`tsgo`). Dereference the
// pnpm isolated-store symlink and return a canonical file:// URL so ESM and
// CJS resolution succeed under NODE_PRESERVE_SYMLINKS=1 and `#`/`?` paths.
// Retirement condition: delete this loader and `@typescript/typescript6` once
// `openapi-typescript` natively supports TypeScript 7 (`tsgo`) without the TS 6 JS API.
const typescript6Url = pathToFileURL(
	realpathSync(fileURLToPath(new URL("../../node_modules/@typescript/typescript6/lib/typescript.js", import.meta.url))),
).href;

registerHooks({
	resolve(specifier, context, nextResolve) {
		if (specifier === "typescript") {
			return { shortCircuit: true, url: typescript6Url };
		}
		return nextResolve(specifier, context);
	},
});
