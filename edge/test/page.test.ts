import assert from "node:assert/strict";
import { test } from "node:test";
import { escapeHtml, parseRoute, renderPage } from "../src/page.ts";

test("parses smart link routes", () => {
  assert.deepEqual(parseRoute("/p/legal-rag"), { slug: "legal-rag", action: "open" });
  assert.deepEqual(parseRoute("/p/legal-rag/status"), { slug: "legal-rag", action: "status" });
  assert.deepEqual(parseRoute("/p/legal-rag/left"), { slug: "legal-rag", action: "left" });
  assert.equal(parseRoute("/p/../etc"), null);
  assert.equal(parseRoute("/admin"), null);
});

test("escapes project names", () => {
  assert.equal(escapeHtml('<b>"x"</b>'), "&lt;b&gt;&quot;x&quot;&lt;/b&gt;");
});

test("fills every placeholder", () => {
  const html = renderPage("{{PROJECT}}|{{STATUS_URL}}|{{LEFT_URL}}|{{EXPECTED}}|{{MODE}}|{{FALLBACK}}", {
    project: "rag <demo>",
    statusUrl: "/p/rag/status?visit=1",
    leftUrl: "/p/rag/left?visit=1",
    expected: 70.4,
    mode: "wait",
    fallback: "",
  });
  assert.equal(html, "rag &lt;demo&gt;|/p/rag/status?visit=1|/p/rag/left?visit=1|70|wait|");
});
