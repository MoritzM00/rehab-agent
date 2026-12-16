import { describe, expect, it } from "vitest";
import { renderMarkdown } from "../lib/markdown/index.ts";

describe("renderMarkdown", () => {
  it("escapes raw HTML across all block types", () => {
    const payloads = [
      "<script>alert(1)</script>",
      "# <img src=x onerror=alert(1)>",
      "- <svg onload=alert(1)>",
      "> <iframe src=javascript:alert(1)></iframe>",
      "| Col |\n| --- |\n| <img src=x onerror=alert(2)> |",
      "```html\n<script>alert(3)</script>\n```",
    ];

    for (const md of payloads) {
      const html = renderMarkdown(md);
      expect(html).not.toMatch(/<script\b/i);
      expect(html).not.toMatch(/<img\b/i);
      expect(html).not.toMatch(/<svg\b/i);
      expect(html).not.toMatch(/<iframe\b/i);
      expect(!/\bonerror\s*=/i.test(html) || html.includes("&lt;img")).toBe(true);
    }
  });

  it("blocks dangerous URL schemes and attribute breakouts", () => {
    const badLinks = [
      "[click](javascript:alert(1))",
      "[click](JaVaScRiPt:alert(1))",
      "[click](data:text/html,<script>alert(1)</script>)",
      "[click](vbscript:msgbox(1))",
      "[click](javascript&#58;alert(1))",
    ];

    for (const md of badLinks) {
      const html = renderMarkdown(md);
      expect(html).not.toContain("<a ");
      expect(html).not.toContain("href=");
    }

    const breakout = renderMarkdown("[link](https://example.com/?a=1&b=\"onclick=\"x&c='y')");
    expect(breakout).toContain(
      '<a href="https://example.com/?a=1&amp;b=&quot;onclick=&quot;x&amp;c=&#39;y&#39;"',
    );
    expect(breakout).not.toContain("&amp;quot;");
    expect(breakout).not.toContain("&amp;#39;");
    expect(breakout).not.toMatch(/\sonclick="/);

    const breakoutParen = renderMarkdown('[link](https://example.com/"onclick="alert(1))');
    expect(breakoutParen).not.toMatch(/\sonclick="/);
    expect(breakoutParen).not.toContain("&amp;quot;");
  });

  it("resists placeholder collisions", () => {
    const attack1 =
      "\u0000LINK0\u0000 and \u0000CODE0\u0000 then `safe` and [ok](https://example.com)";
    const html1 = renderMarkdown(attack1);
    expect((html1.match(/<a /g) ?? []).length).toBe(1);
    expect((html1.match(/<code>/g) ?? []).length).toBe(1);
    expect(html1).toContain("\u0000LINK0\u0000");
    expect(html1).toContain("\u0000CODE0\u0000");

    const attack2 = "\uE000LINK0\uE000 [ok](https://example.com) \uE000CODE0\uE000 `code`";
    const html2 = renderMarkdown(attack2);
    expect((html2.match(/<a /g) ?? []).length).toBe(1);
    expect((html2.match(/<code>/g) ?? []).length).toBe(1);
    expect(html2).toContain("\uE000LINK0\uE000");
  });

  it("handles fenced code info strings, formatted links, tables, and recursion cap", () => {
    const cppHtml = renderMarkdown("```c++\nint x = 1;\n```\n\nAfter code **prose**.");
    expect(cppHtml).toContain("<pre><code>int x = 1;</code></pre>");
    expect(cppHtml).toContain("<p>After code <strong>prose</strong>.</p>");

    const pyHtml = renderMarkdown("```python example\nprint('hi')\n```\n\nNext paragraph.");
    expect(pyHtml).toContain("<pre><code>print(&#39;hi&#39;)</code></pre>");
    expect(pyHtml).toContain("<p>Next paragraph.</p>");

    expect(renderMarkdown("[**bold** and `code`](https://example.com)")).toBe(
      '<p><a href="https://example.com" target="_blank" rel="noopener noreferrer"><strong>bold</strong> and <code>code</code></a></p>',
    );

    const xssInLink = renderMarkdown("[**<img onerror=alert(1)>**](https://example.com)");
    expect(xssInLink).not.toMatch(/<img\b/i);
    expect(xssInLink).toContain("<strong>&lt;img onerror=alert(1)&gt;</strong>");

    const escapedBrackets = renderMarkdown("[E3 Rehab \\[Part 1\\]](https://example.com)");
    expect(escapedBrackets).toContain(">E3 Rehab [Part 1]</a>");

    const tableMd = [
      "| Exercise | Cue |",
      "| --- | --- |",
      "| A \\| B | Keep `x | y` steady |",
    ].join("\n");
    const tableHtml = renderMarkdown(tableMd);
    expect(tableHtml).toContain("<td>A | B</td>");
    expect(tableHtml).toContain("<td>Keep <code>x | y</code> steady</td>");

    const deepQuote = `${"> ".repeat(40)}deep text`;
    const deepHtml = renderMarkdown(deepQuote);
    expect(deepHtml).toContain("deep text");
    expect((deepHtml.match(/<blockquote>/g) ?? []).length).toBeLessThanOrEqual(12);
  });

  it("resists ReDoS, preserves balanced parens, blocks code in URLs, and handles entity autolinks", () => {
    const evil = `[${"\\[".repeat(45)}`;
    const t0 = performance.now();
    const evilHtml = renderMarkdown(evil);
    const elapsedMs = performance.now() - t0;
    expect(elapsedMs).toBeLessThan(200);
    expect(evilHtml).not.toContain("<a ");

    const wiki = renderMarkdown("[Tendon](https://en.wikipedia.org/wiki/Tendon_(anatomy))");
    expect(wiki).toContain('href="https://en.wikipedia.org/wiki/Tendon_(anatomy)"');

    const doi = renderMarkdown("[Paper](https://doi.org/10.1002/(SICI)1097-0142)");
    expect(doi).toContain('href="https://doi.org/10.1002/(SICI)1097-0142"');

    const codeInLink = renderMarkdown("[click](https://example.com/`foo`)");
    expect(codeInLink).not.toContain("<a ");
    expect(codeInLink).not.toContain('href="');

    const codeInBare = renderMarkdown("Visit https://example.com/`foo` now");
    expect(codeInBare).not.toContain("<a ");

    const angle = renderMarkdown("See <https://example.com/a>.");
    expect(angle).toContain('href="https://example.com/a"');
    expect(angle).not.toContain("&amp;gt");
  });

  it("renders nested and loose ordered lists accurately", () => {
    const nestedMd = [
      "1. **Stage 1: Isometrics**",
      "   - Used for pain relief.",
      "   - Holds at ~60 deg.",
      "2. **Stage 2: HSR**",
      "   - Progressive heavy slow loading.",
      "3. **Stage 3: Plyometrics**",
      "   - Energy storage drills.",
    ].join("\n");
    const nestedHtml = renderMarkdown(nestedMd);
    expect((nestedHtml.match(/<ol\b/g) ?? []).length).toBe(1);
    expect((nestedHtml.match(/<ul>/g) ?? []).length).toBe(3);
    expect(nestedHtml).toContain(
      "<strong>Stage 1: Isometrics</strong><ul><li>Used for pain relief.</li>",
    );
    expect(nestedHtml).toContain(
      "<strong>Stage 2: HSR</strong><ul><li>Progressive heavy slow loading.</li>",
    );

    expect(renderMarkdown("1. First\n\n2. Second\n\n3. Third")).toBe(
      "<ol><li>First</li><li>Second</li><li>Third</li></ol>",
    );

    expect(renderMarkdown("3. Third\n4. Fourth")).toBe(
      '<ol start="3"><li>Third</li><li>Fourth</li></ol>',
    );

    expect(renderMarkdown("1. Outer\n   - Mid\n     1. Inner A\n     2. Inner B\n2. Outer 2")).toBe(
      "<ol><li>Outer<ul><li>Mid<ol><li>Inner A</li><li>Inner B</li></ol></li></ul></li><li>Outer 2</li></ol>",
    );
  });
});
