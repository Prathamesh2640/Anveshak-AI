// NFR-X2: the JavaScript the first view needs is at most 150 KB gzip. Also: nothing is loaded from elsewhere.
import { readFileSync } from "node:fs";
import { gzipSync } from "node:zlib";

const LIMIT = 150 * 1024;
const dist = new URL("../dist/", import.meta.url);
const page = readFileSync(new URL("index.html", dist), "utf8");

const elsewhere = [...page.matchAll(/(?:src|href)="((?:https?:)?\/\/[^"]*)"/g)].map((found) => found[1]);
if (elsewhere.length) throw new Error(`loaded from elsewhere: ${elsewhere.join(", ")}`);

// entry scripts and what they preload
const scripts = [...page.matchAll(/(?:src|href)="\/([^"]+\.js)"/g)].map((found) => found[1]);
if (!scripts.length) throw new Error("no script found in dist/index.html: build first");

const total = scripts.reduce((sum, name) => sum + gzipSync(readFileSync(new URL(name, dist))).length, 0);
console.log(`initial JS: ${(total / 1024).toFixed(1)} KB gzip of ${LIMIT / 1024}`);
if (total > LIMIT) process.exit(1);
