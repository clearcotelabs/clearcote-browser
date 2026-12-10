#!/usr/bin/env node
// `clearcote` command-line entry. All logic lives in ./cli-commands.ts so it can be imported and
// tested without running anything; this file only runs it.
import { main } from "./cli-commands.js";

// If the command never finishes but nothing keeps Node busy any more (a library that stops calling back,
// as extract-zip did on Node 26), Node would exit 0 as if it had worked. Report it as a failure instead.
let settled = false;
process.on("beforeExit", () => {
  if (settled) return;
  settled = true;
  process.stderr.write("clearcote: stopped before the command finished (a step never completed). Nothing was changed; run it again, or report it with your Node version.\n");
  process.exitCode = 1;
});

main().then(
  () => {
    settled = true;
  },
  (e) => {
    settled = true;
    process.stderr.write(`clearcote: ${(e as Error).message}\n`);
    process.exitCode = 1;
  },
);
