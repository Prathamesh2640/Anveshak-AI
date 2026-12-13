import { describe, expect, test } from "vitest";
import { type Frame, parseSSE } from "./api";

function read(chunks: string[]): { frames: Frame[]; rest: string } {
  const frames: Frame[] = [];
  let rest = "";
  for (const chunk of chunks) {
    const parsed = parseSSE(rest + chunk);
    let next = parsed.next();
    for (; !next.done; next = parsed.next()) frames.push(next.value);
    rest = next.value;
  }
  return { frames, rest };
}

const STREAM = 'id: 1\nevent: ack\ndata: {"a":1}\n\n: keep-alive\n\nid: 2\nevent: card\ndata: {"b":"क"}\n\n';

describe("parseSSE", () => {
  test("reads whole frames with their ids and skips comments", () => {
    expect(read([STREAM]).frames).toEqual([
      { id: "1", event: "ack", data: '{"a":1}' },
      { id: "2", event: "card", data: '{"b":"क"}' },
    ]);
  });

  test("gives the same frames however the bytes are split", () => {
    for (let cut = 0; cut <= STREAM.length; cut++) {
      expect(read([STREAM.slice(0, cut), STREAM.slice(cut)])).toEqual(read([STREAM]));
    }
    expect(read([...STREAM])).toEqual(read([STREAM]));
  });

  test("joins data lines and keeps an unfinished frame", () => {
    expect(read(["event: x\ndata: one\ndata: two\n\nevent: y\ndata: thr"])).toEqual({
      frames: [{ event: "x", data: "one\ntwo" }],
      rest: "event: y\ndata: thr",
    });
  });

  test("accepts CRLF line ends", () => {
    expect(read(["event: x\r\ndata: 1\r\n\r\n"]).frames).toEqual([{ event: "x", data: "1" }]);
  });
});
