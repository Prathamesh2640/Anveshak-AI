// @vitest-environment node
/** The page asks for its logo and favicon by path: the development server must hand both over from web/public. */
import { createServer } from "vite";
import { expect, test } from "vitest";

test("the development server serves the logo and the favicon", async () => {
  const server = await createServer({ server: { port: 0, strictPort: false }, logLevel: "silent" });
  try {
    await server.listen();
    const base = `http://localhost:${(server.httpServer!.address() as { port: number }).port}`;
    const page = await (await fetch(base + "/")).text();
    const favicon = /rel="icon"[^>]*href="([^"]+)"/.exec(page)![1];
    const app = await (await fetch(base + "/src/App.tsx")).text();
    const logo = /"([^"]*icon-192\.png[^"]*)"/.exec(app)![1];
    for (const path of [favicon, logo.replace(/\?import$/, "")]) {
      const answer = await fetch(new URL(path, base + "/"));
      expect([path, answer.status, answer.headers.get("content-type")]).toEqual([path, 200, "image/png"]);
    }
  } finally {
    await server.close();
  }
});
