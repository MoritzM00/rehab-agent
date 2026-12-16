"""Tests for XSS-safe browser Markdown rendering, ReDoS resilience, and SSE JS parsing."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC_DIR = Path(__file__).resolve().parents[2] / "src" / "rehab_agent" / "web" / "static"


def _run_node(script: str, *args: str) -> None:
    node_bin = shutil.which("node")
    if node_bin is None:
        if os.getenv("CI"):
            pytest.fail("Node.js is required in CI for XSS/Markdown tests")
        pytest.skip("Node.js not available in test environment")

    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script, *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Node test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )


def test_ci_node_guard_fails_when_node_missing_in_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)
    monkeypatch.setenv("CI", "true")
    with pytest.raises(pytest.fail.Exception, match="Node.js is required in CI"):
        _run_node("console.log('ok');")


def test_markdown_escapes_raw_html_across_all_block_types() -> None:
    script = """
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const { renderMarkdown } = await import(pathToFileURL(process.argv[1]).href);

const payloads = [
  "<script>alert(1)</script>",
  "# <img src=x onerror=alert(1)>",
  "- <svg onload=alert(1)>",
  "> <iframe src=javascript:alert(1)></iframe>",
  "| Col |\\n| --- |\\n| <img src=x onerror=alert(2)> |",
  "```html\\n<script>alert(3)</script>\\n```",
];

for (const md of payloads) {
  const html = renderMarkdown(md);
  assert.ok(!/<script\\b/i.test(html), `Unescaped <script> in: ${html}`);
  assert.ok(!/<img\\b/i.test(html), `Unescaped <img> in: ${html}`);
  assert.ok(!/<svg\\b/i.test(html), `Unescaped <svg> in: ${html}`);
  assert.ok(!/<iframe\\b/i.test(html), `Unescaped <iframe> in: ${html}`);
  assert.ok(!/\\bonerror\\s*=/i.test(html) || html.includes("&lt;img"), `Event handler in: ${html}`);
}
"""
    _run_node(script, str(STATIC_DIR / "markdown.js"))


def test_markdown_blocks_dangerous_url_schemes_and_attribute_breakouts() -> None:
    script = """
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const { renderMarkdown } = await import(pathToFileURL(process.argv[1]).href);

const badLinks = [
  "[click](javascript:alert(1))",
  "[click](JaVaScRiPt:alert(1))",
  "[click](data:text/html,<script>alert(1)</script>)",
  "[click](vbscript:msgbox(1))",
  "[click](javascript&#58;alert(1))",
];

for (const md of badLinks) {
  const html = renderMarkdown(md);
  assert.ok(!html.includes("<a "), `Unsafe scheme rendered as anchor: ${html}`);
  assert.ok(!html.includes("href="), `Unsafe scheme leaked href: ${html}`);
}

// Attribute breakout attempts stay safely escaped inside href without double-escaping.
const breakout = renderMarkdown('[link](https://example.com/?a=1&b="onclick="x&c=\\'y\\')');
assert.ok(
  breakout.includes(
    '<a href="https://example.com/?a=1&amp;b=&quot;onclick=&quot;x&amp;c=&#39;y&#39;"'
  ),
  breakout
);
assert.ok(!breakout.includes("&amp;quot;"), `Double-escaped quote: ${breakout}`);
assert.ok(!breakout.includes("&amp;#39;"), `Double-escaped apostrophe: ${breakout}`);
assert.ok(!/\\sonclick="/.test(breakout), `Attribute breakout occurred: ${breakout}`);

const breakoutParen = renderMarkdown('[link](https://example.com/"onclick="alert(1))');
assert.ok(!/\\sonclick="/.test(breakoutParen), `Attribute breakout occurred: ${breakoutParen}`);
assert.ok(!breakoutParen.includes("&amp;quot;"), `Double-escaped quote: ${breakoutParen}`);
"""
    _run_node(script, str(STATIC_DIR / "markdown.js"))


def test_markdown_resists_placeholder_collisions() -> None:
    script = """
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const { renderMarkdown } = await import(pathToFileURL(process.argv[1]).href);

const attack1 = "\\u0000LINK0\\u0000 and \\u0000CODE0\\u0000 then `safe` and [ok](https://example.com)";
const html1 = renderMarkdown(attack1);
assert.equal((html1.match(/<a /g) || []).length, 1);
assert.equal((html1.match(/<code>/g) || []).length, 1);
assert.ok(html1.includes("\\u0000LINK0\\u0000"));
assert.ok(html1.includes("\\u0000CODE0\\u0000"));

const attack2 = "\\uE000LINK0\\uE000 [ok](https://example.com) \\uE000CODE0\\uE000 `code`";
const html2 = renderMarkdown(attack2);
assert.equal((html2.match(/<a /g) || []).length, 1);
assert.equal((html2.match(/<code>/g) || []).length, 1);
assert.ok(html2.includes("\\uE000LINK0\\uE000"));
"""
    _run_node(script, str(STATIC_DIR / "markdown.js"))


def test_markdown_fenced_code_info_strings_links_tables_and_recursion_cap() -> None:
    script = """
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const { renderMarkdown } = await import(pathToFileURL(process.argv[1]).href);

// Fenced code blocks with c++ or spaced info strings must NOT swallow subsequent prose.
const cppMd = "```c++\\nint x = 1;\\n```\\n\\nAfter code **prose**.";
const cppHtml = renderMarkdown(cppMd);
assert.ok(cppHtml.includes("<pre><code>int x = 1;</code></pre>"), cppHtml);
assert.ok(cppHtml.includes("<p>After code <strong>prose</strong>.</p>"), cppHtml);

const pyMd = "```python example\\nprint('hi')\\n```\\n\\nNext paragraph.";
const pyHtml = renderMarkdown(pyMd);
assert.ok(pyHtml.includes("<pre><code>print(&#39;hi&#39;)</code></pre>"), pyHtml);
assert.ok(pyHtml.includes("<p>Next paragraph.</p>"), pyHtml);

// Nested bold, inline code, and escaped brackets inside link labels (XSS-safe).
const boldLink = renderMarkdown("[**bold** and `code`](https://example.com)");
assert.equal(
  boldLink,
  '<p><a href="https://example.com" target="_blank" rel="noopener noreferrer"><strong>bold</strong> and <code>code</code></a></p>'
);

const xssInLink = renderMarkdown("[**<img onerror=alert(1)>**](https://example.com)");
assert.ok(!/<img\\b/i.test(xssInLink), xssInLink);
assert.ok(xssInLink.includes("<strong>&lt;img onerror=alert(1)&gt;</strong>"), xssInLink);

const escapedBrackets = renderMarkdown("[E3 Rehab \\\\[Part 1\\\\]](https://example.com)");
assert.ok(escapedBrackets.includes(">E3 Rehab [Part 1]</a>"), escapedBrackets);

// Escaped pipes and inline backtick pipes in GFM tables stay inside their cells.
const tableMd = [
  "| Exercise | Cue |",
  "| --- | --- |",
  "| A \\\\| B | Keep `x | y` steady |",
].join("\\n");
const tableHtml = renderMarkdown(tableMd);
assert.ok(tableHtml.includes("<td>A | B</td>"), tableHtml);
assert.ok(tableHtml.includes("<td>Keep <code>x | y</code> steady</td>"), tableHtml);

// Deep nested blockquotes hit the recursion depth cap cleanly without crashing.
const deepQuote = "> ".repeat(40) + "deep text";
const deepHtml = renderMarkdown(deepQuote);
assert.ok(deepHtml.includes("deep text"), deepHtml);
assert.ok((deepHtml.match(/<blockquote>/g) || []).length <= 12, deepHtml);
"""
    _run_node(script, str(STATIC_DIR / "markdown.js"))


def test_sse_stream_handles_split_crlf_and_trailing_eof_block() -> None:
    script = """
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const { streamSseResponse } = await import(pathToFileURL(process.argv[1]).href);

const enc = new TextEncoder();
const chunks = [
  enc.encode('event: text_delta\\r'),
  enc.encode('\\ndata: {"text":"hello"}\\r\\n\\r'),
  enc.encode('\\nevent: done\\ndata: {"ok":true}'),
];

const stream = new ReadableStream({
  start(controller) {
    for (const c of chunks) controller.enqueue(c);
    controller.close();
  },
});

const events = [];
await streamSseResponse({ body: stream }, (event, data) => {
  events.push({ event, data });
});

assert.deepEqual(events, [
  { event: "text_delta", data: { text: "hello" } },
  { event: "done", data: { ok: true } },
]);
"""
    _run_node(script, str(STATIC_DIR / "sse.js"))


def test_markdown_redos_balanced_parens_code_in_url_and_entity_autolinks() -> None:
    script = """
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const { renderMarkdown } = await import(pathToFileURL(process.argv[1]).href);

// Linear-time link scanning resists ReDoS on unclosed '[' with many escaped brackets.
const evil = "[" + "\\\\[".repeat(45);
const t0 = performance.now();
const evilHtml = renderMarkdown(evil);
const elapsedMs = performance.now() - t0;
assert.ok(elapsedMs < 200, `Expected linear-time render, took ${elapsedMs}ms`);
assert.ok(!evilHtml.includes("<a "));

// Balanced parentheses in DOI and Wikipedia URLs stay intact.
const wiki = renderMarkdown("[Tendon](https://en.wikipedia.org/wiki/Tendon_(anatomy))");
assert.ok(wiki.includes('href="https://en.wikipedia.org/wiki/Tendon_(anatomy)"'), wiki);

const doi = renderMarkdown("[Paper](https://doi.org/10.1002/(SICI)1097-0142)");
assert.ok(doi.includes('href="https://doi.org/10.1002/(SICI)1097-0142"'), doi);

// Inline code spans must never be restored inside href attributes.
const codeInLink = renderMarkdown("[click](https://example.com/`foo`)");
assert.ok(!codeInLink.includes("<a "), codeInLink);
assert.ok(!codeInLink.includes('href="'), codeInLink);

const codeInBare = renderMarkdown("Visit https://example.com/`foo` now");
assert.ok(!codeInBare.includes("<a "), codeInBare);

// Angle-bracketed and quoted autolinks must not absorb HTML entities into href.
const angle = renderMarkdown("See <https://example.com/a>.");
assert.ok(angle.includes('href="https://example.com/a"'), angle);
assert.ok(!angle.includes("&amp;gt"), angle);
"""
    _run_node(script, str(STATIC_DIR / "markdown.js"))


def test_sse_null_payload_reader_release_and_sync_slash_keydown() -> None:
    script = """
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const { parseSseBlock, streamSseResponse } = await import(pathToFileURL(process.argv[1]).href);
const { handleSlashKeydown } = await import(pathToFileURL(process.argv[2]).href);

assert.deepEqual(parseSseBlock("event: test\\ndata: null"), {
  event: "test",
  data: { raw: null },
});

const enc = new TextEncoder();
const stream = new ReadableStream({
  start(controller) {
    controller.enqueue(enc.encode('event: text_delta\\ndata: {"text":"hi"}\\n\\n'));
    controller.close();
  },
});
let threw = false;
try {
  await streamSseResponse({ body: stream }, () => {
    throw new Error("handler boom");
  });
} catch (err) {
  threw = err.message === "handler boom";
}
assert.equal(threw, true);
assert.equal(stream.locked, false, "Reader lock must be released on handler error");

// handleSlashKeydown must be synchronous so e.preventDefault() runs during dispatch.
let prevented = false;
const els = { slashMenu: { hidden: true }, messageInput: { value: "" } };
const state = { slashMatches: [], slashSelectedIndex: 0 };
const res = handleSlashKeydown(
  { key: "Enter", shiftKey: false, isComposing: false, preventDefault() { prevented = true; } },
  els,
  state,
  () => {}
);
assert.equal(res, false);
assert.equal(prevented, false);

const composingRes = handleSlashKeydown(
  { key: "Enter", shiftKey: false, isComposing: true, preventDefault() { prevented = true; } },
  { slashMenu: { hidden: false }, messageInput: { value: "/h" } },
  { slashMatches: [{ label: "/help", insertText: "/help", autoSubmit: true }], slashSelectedIndex: 0 },
  () => {}
);
assert.equal(composingRes, false);
assert.equal(prevented, false);
"""
    _run_node(script, str(STATIC_DIR / "sse.js"), str(STATIC_DIR / "slash.js"))


def test_web_markdown_renders_nested_and_loose_ordered_lists() -> None:
    node_bin = shutil.which("node")
    if node_bin is None:
        if os.getenv("CI"):
            pytest.fail("Node.js is required in CI for XSS/Markdown tests")
        pytest.skip("Node.js not available in test environment")

    markdown_js = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "rehab_agent"
        / "web"
        / "static"
        / "markdown.js"
    )
    script = """
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const { renderMarkdown } = await import(pathToFileURL(process.argv[1]).href);

// Ordered list with nested bullet points stays a single <ol> with nested <ul>s.
const nestedMd = [
  "1. **Stage 1: Isometrics**",
  "   - Used for pain relief.",
  "   - Holds at ~60 deg.",
  "2. **Stage 2: HSR**",
  "   - Progressive heavy slow loading.",
  "3. **Stage 3: Plyometrics**",
  "   - Energy storage drills.",
].join("\\n");
const nestedHtml = renderMarkdown(nestedMd);
assert.equal((nestedHtml.match(/<ol\\b/g) || []).length, 1);
assert.equal((nestedHtml.match(/<ul>/g) || []).length, 3);
assert.ok(nestedHtml.includes("<strong>Stage 1: Isometrics</strong><ul><li>Used for pain relief.</li>"));
assert.ok(nestedHtml.includes("<strong>Stage 2: HSR</strong><ul><li>Progressive heavy slow loading.</li>"));

// Loose ordered list with blank lines stays a single <ol>.
const looseHtml = renderMarkdown("1. First\\n\\n2. Second\\n\\n3. Third");
assert.equal(looseHtml, "<ol><li>First</li><li>Second</li><li>Third</li></ol>");

// Explicit non-1 start preserves start attribute.
const startHtml = renderMarkdown("3. Third\\n4. Fourth");
assert.equal(startHtml, '<ol start="3"><li>Third</li><li>Fourth</li></ol>');

// Deep 3-level nesting works cleanly.
const deepHtml = renderMarkdown("1. Outer\\n   - Mid\\n     1. Inner A\\n     2. Inner B\\n2. Outer 2");
assert.equal(
  deepHtml,
  "<ol><li>Outer<ul><li>Mid<ol><li>Inner A</li><li>Inner B</li></ol></li></ul></li><li>Outer 2</li></ol>"
);
"""
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script, str(markdown_js)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node markdown test failed:\n{proc.stderr}\n{proc.stdout}"
