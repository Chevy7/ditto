#!/usr/bin/env bun
// ─────────────────────────────────────────────
// Ditto Token Dead-Link Audit
// Scans var(--xxx) references and verifies :root definitions exist
// ─────────────────────────────────────────────

import { readFileSync, readdirSync, statSync } from "node:fs";
import { resolve, dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(__dirname, "..");
const TOKENS_DIR = resolve(ROOT, "src/styles/design-tokens");
const STYLES_DIR = resolve(ROOT, "src/styles");

// ── Collect all :root token declarations ──

function collectAllDeclarations() {
  const declarations = new Set();
  const themeInlineDecls = new Set();

  // 1. All design-tokens/*.css files
  const tokenFiles = readdirSync(TOKENS_DIR)
    .filter((f) => f.endsWith(".css"))
    .sort();

  for (const file of tokenFiles) {
    const css = readFileSync(join(TOKENS_DIR, file), "utf-8");
    const re = /(?:^|\n)\s*--([a-zA-Z0-9_-]+)\s*:/g;
    let match;
    while ((match = re.exec(css)) !== null) {
      declarations.add(`--${match[1]}`);
    }
  }

  // 2. globals.css :root block + @theme inline
  const globalsCss = readFileSync(join(STYLES_DIR, "globals.css"), "utf-8");

  const rootRe = /:root\s*\{([^}]*)\}/gs;
  let rootMatch;
  while ((rootMatch = rootRe.exec(globalsCss)) !== null) {
    const declRe = /--([a-zA-Z0-9_-]+)\s*:/g;
    let decl;
    while ((decl = declRe.exec(rootMatch[1])) !== null) {
      declarations.add(`--${decl[1]}`);
    }
  }

  // @theme inline declarations — self-references within @theme inline are valid
  const themeInlineMatch = globalsCss.match(/@theme\s+inline\s*\{([^}]*)\}/s);
  if (themeInlineMatch) {
    const declRe = /--([a-zA-Z0-9_-]+)\s*:/g;
    let decl;
    while ((decl = declRe.exec(themeInlineMatch[1])) !== null) {
      themeInlineDecls.add(`--${decl[1]}`);
    }
  }

  return { declarations, themeInlineDecls, globalsCss, themeInlineMatch };
}

// ── Extract var() references from CSS ──

function extractVarRefs(cssText) {
  const refs = [];
  const re = /var\(\s*--([a-zA-Z0-9_-]+)/g;
  let match;
  while ((match = re.exec(cssText)) !== null) {
    refs.push(`--${match[1]}`);
  }
  return refs;
}

// ── Extract Tailwind arbitrary-value variable shorthands from TS/TSX ──
// Matches `bg-(--token)` / `text-[--token]` shorthands, incl. modifiers:
// opacity `(--token/50)`, fallback `(--token|--fallback)`, data-type
// prefix `(length:--token)`. The `-(`/`-[` prefixes exclude `var(--token)`
// in JS template strings.
//
// Component-local declarations `[--token: value]` (Tailwind arbitrary
// property) define a scoped variable, not a design-token reference —
// collectLocalVarDeclarations returns them for per-file exemption (file
// granularity: a declaration anywhere in the file exempts its references).

function extractShorthandRefs(sourceText) {
  const refs = [];
  const paren = /-\((?:[a-z-]+:)?--([a-zA-Z0-9_-]+)(?:[/|][^)]*)?\)/g;
  const bracket = /-\[(?:[a-z-]+:)?--([a-zA-Z0-9_-]+)(?:[/|][^\]]*)?\]/g;
  for (const re of [paren, bracket]) {
    let match;
    while ((match = re.exec(sourceText)) !== null) {
      refs.push(`--${match[1]}`);
    }
  }
  return refs;
}

function collectLocalVarDeclarations(sourceText) {
  const declared = new Set();
  // requires a non-empty value after the colon — empty `[--x:]` doesn't exempt
  const re = /\[--([a-zA-Z0-9_-]+)\s*:[^\s\]]/g;
  let match;
  while ((match = re.exec(sourceText)) !== null) {
    declared.add(`--${match[1]}`);
  }
  return declared;
}

function walkSourceFiles(dir, extensions, exclude, files = []) {
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) {
      walkSourceFiles(path, extensions, exclude, files);
    } else if (extensions.some((ext) => entry.endsWith(ext)) && !exclude.some((ex) => entry.includes(ex))) {
      files.push(path);
    }
  }
  return files;
}

// ── Known safe var() patterns (Tailwind internals) ──

const SAFE_REFS = new Set([
  "--tw-shadow",
  "--tw-shadow-color",
  "--tw-ring-offset-shadow",
  "--tw-ring-shadow",
  "--tw-translate-x",
  "--tw-translate-y",
  "--tw-rotate",
  "--tw-skew-x",
  "--tw-skew-y",
  "--tw-scale-x",
  "--tw-scale-y",
  "--tw-gradient-from",
  "--tw-gradient-via",
  "--tw-gradient-to",
  "--tw-gradient-stops",
  "--tw-gradient-position",
]);

// ── Main ──

function main() {
  const { declarations, themeInlineDecls, globalsCss, themeInlineMatch } = collectAllDeclarations();
  console.log(`\n## Token Dead-Link Audit\n`);
  console.log(`Declared tokens: ${declarations.size}\n`);

  const allResults = [];
  let totalDead = 0;

  // 1. Check design-tokens/*.css
  console.log("### src/styles/design-tokens/\n");
  const tokenCssFiles = readdirSync(TOKENS_DIR)
    .filter((f) => f.endsWith(".css"))
    .sort();

  for (const file of tokenCssFiles) {
    const css = readFileSync(join(TOKENS_DIR, file), "utf-8");
    const refs = extractVarRefs(css);
    const deadLinks = [];
    for (const ref of refs) {
      if (SAFE_REFS.has(ref)) continue;
      if (!declarations.has(ref)) {
        deadLinks.push(ref);
      }
    }
    if (deadLinks.length > 0) {
      const unique = [...new Set(deadLinks)];
      allResults.push({ file: `design-tokens/${file}`, deadLinks: unique });
      totalDead += unique.length;
      console.log(`#### design-tokens/${file}`);
      for (const link of unique) {
        console.log(`  - ${link}`);
      }
      console.log("");
    }
  }

  // 2. Check globals.css :root blocks
  console.log("### src/styles/globals.css (:root block)\n");
  const rootRe = /:root\s*\{([^}]*)\}/gs;
  let rootMatch;
  while ((rootMatch = rootRe.exec(globalsCss)) !== null) {
    const refs = extractVarRefs(rootMatch[1]);
    const deadLinks = [];
    for (const ref of refs) {
      if (SAFE_REFS.has(ref)) continue;
      if (!declarations.has(ref)) {
        deadLinks.push(ref);
      }
    }
    if (deadLinks.length > 0) {
      const unique = [...new Set(deadLinks)];
      allResults.push({ file: "globals.css (:root)", deadLinks: unique });
      totalDead += unique.length;
      for (const link of unique) {
        console.log(`  - ${link}`);
      }
    }
  }

  // 3. Check @theme inline for var() refs that don't resolve to :root
  console.log("### src/styles/globals.css (@theme inline → :root validation)\n");
  if (themeInlineMatch) {
    const themeRefs = extractVarRefs(themeInlineMatch[1]);
    const deadLinks = [];
    for (const ref of themeRefs) {
      if (SAFE_REFS.has(ref)) continue;
      if (themeInlineDecls.has(ref)) continue; // self-reference is valid
      if (!declarations.has(ref)) {
        deadLinks.push(ref);
      }
    }
    if (deadLinks.length > 0) {
      const unique = [...new Set(deadLinks)];
      allResults.push({ file: "globals.css (@theme inline)", deadLinks: unique });
      totalDead += unique.length;
      for (const link of unique) {
        console.log(`  - ${link} (referenced in @theme inline but not in :root)`);
      }
      console.log("");
    } else {
      console.log("All @theme inline var() refs resolve to :root declarations or self-references.\n");
    }
  }

  // 4. Check theme override files
  const themesDir = join(STYLES_DIR, "themes");
  try {
    const themeFiles = readdirSync(themesDir).filter((f) => f.endsWith(".css")).sort();
    console.log("### src/styles/themes/\n");
    for (const file of themeFiles) {
      const css = readFileSync(join(themesDir, file), "utf-8");
      const refs = extractVarRefs(css);
      const deadLinks = [];
      for (const ref of refs) {
        if (SAFE_REFS.has(ref)) continue;
        if (!declarations.has(ref)) {
          deadLinks.push(ref);
        }
      }
      if (deadLinks.length > 0) {
        const unique = [...new Set(deadLinks)];
        allResults.push({ file: `themes/${file}`, deadLinks: unique });
        totalDead += unique.length;
        console.log(`#### themes/${file}`);
        for (const link of unique) {
          console.log(`  - ${link}`);
        }
        console.log("");
      }
    }
  } catch {
    // themes dir may not exist
  }

  // 5. Check Tailwind variable shorthands in src TS/TSX (#237/#553: 全量门禁。
  //    测试/故事文件排除——注释/示例文本非真实引用；同文件 `[--x:]`
  //    本地声明的变量按组件作用域豁免)
  console.log("### src/ TS/TSX Tailwind variable shorthands\n");
  const sourceFiles = walkSourceFiles(join(ROOT, "src"), [".tsx", ".ts"], [".test.", ".stories."]);
  let shorthandChecked = 0;
  let shorthandDeadLinks = 0;
  for (const filePath of sourceFiles) {
    const source = readFileSync(filePath, "utf-8");
    const refs = extractShorthandRefs(source);
    if (refs.length === 0) continue;
    shorthandChecked++;
    const localDeclarations = collectLocalVarDeclarations(source);
    const fileDeadLinks = new Map(); // token -> occurrences
    for (const ref of refs) {
      if (SAFE_REFS.has(ref) || themeInlineDecls.has(ref) || declarations.has(ref)) continue;
      if (localDeclarations.has(ref)) continue;
      fileDeadLinks.set(ref, (fileDeadLinks.get(ref) ?? 0) + 1);
    }
    if (fileDeadLinks.size > 0) {
      shorthandDeadLinks += [...fileDeadLinks.values()].reduce((sum, n) => sum + n, 0);
      console.log(`  - ${relative(ROOT, filePath)}`);
      for (const [link] of fileDeadLinks) {
        console.log(`      ${link}`);
      }
    }
  }
  totalDead += shorthandDeadLinks;
  console.log(`Checked ${shorthandChecked} source files, ${shorthandDeadLinks} dead link(s).\n`);

  // 7. Summary
  console.log("---\n");
  console.log(`Total dead links: ${totalDead}`);
  if (totalDead === 0) {
    console.log("All var() references resolve to declared tokens.");
  }

  // Exit 0 always — informational audit. Use --ci to gate on failures.
  const isCI = process.argv.includes("--ci");
  process.exit(isCI && totalDead > 0 ? 1 : 0);
}

main();
