import { describe, expect, it } from "vitest";
import { renderMarkdown } from "../lib/markdown/index.ts";

function toDom(markdown: string): HTMLDivElement {
  const el = document.createElement("div");
  el.innerHTML = renderMarkdown(markdown);
  return el;
}

describe("renderMarkdown security", () => {
  it("escapes raw HTML across all block types", () => {
    const payloads = [
      "<script>alert(1)</script>",
      "# <img src=x onerror=alert(1)>",
      "- <svg onload=alert(1)>",
      "> <iframe src=javascript:alert(1)></iframe>",
      "| Col |\n| --- |\n| <img src=x onerror=alert(2)> |",
      "```html\n<script>alert(3)</script>\n```",
      "Inline <b onmouseover=alert(4)>bold</b> text",
    ];

    for (const md of payloads) {
      const dom = toDom(md);
      expect(dom.querySelector("script, img, svg, iframe, b")).toBeNull();
      for (const el of dom.querySelectorAll("*")) {
        for (const attr of el.getAttributeNames()) {
          expect(attr.startsWith("on")).toBe(false);
        }
      }
    }
  });

  it("blocks dangerous URL schemes and attribute breakouts", () => {
    const badLinks = [
      "[click](javascript:alert(1))",
      "[click](JaVaScRiPt:alert(1))",
      "[click](data:text/html,<script>alert(1)</script>)",
      "[click](vbscript:msgbox(1))",
      "[click](javascript&#58;alert(1))",
      "<javascript:alert(1)>",
      "[click](/relative/path)",
    ];

    for (const md of badLinks) {
      const html = renderMarkdown(md);
      expect(html).not.toContain("<a ");
      expect(html).not.toContain("href=");
    }

    const breakout = toDom("[link](https://example.com/?a=1&b=\"onclick=\"x&c='y')");
    const anchor = breakout.querySelector("a");
    expect(anchor).not.toBeNull();
    expect(anchor?.getAttributeNames().sort()).toEqual(["href", "rel", "target"]);
  });

  it("renders images as safe outbound links instead of embedding them", () => {
    const dom = toDom("![Demo](https://example.com/x.png) ![Bad](javascript:alert(1))");
    expect(dom.querySelector("img")).toBeNull();
    const links = dom.querySelectorAll("a");
    expect(links).toHaveLength(1);
    expect(links[0]?.getAttribute("href")).toBe("https://example.com/x.png");
    expect(links[0]?.textContent).toBe("Demo");
  });

  it("opens links in a new tab with noopener", () => {
    for (const md of ["[a](https://example.com)", "<https://example.com>", "https://example.com"]) {
      const anchor = toDom(md).querySelector("a");
      expect(anchor?.getAttribute("href")).toBe("https://example.com");
      expect(anchor?.getAttribute("target")).toBe("_blank");
      expect(anchor?.getAttribute("rel")).toBe("noopener noreferrer");
    }
  });

  it("resists pathological input and keeps deeply nested text", () => {
    const evil = `[${"\\[".repeat(5000)}`;
    const t0 = performance.now();
    const evilHtml = renderMarkdown(evil);
    expect(performance.now() - t0).toBeLessThan(500);
    expect(evilHtml).not.toContain("<a ");

    const deepHtml = renderMarkdown(`${"> ".repeat(40)}deep text`);
    expect(deepHtml).toContain("deep text");
    expect((deepHtml.match(/<blockquote>/g) ?? []).length).toBe(40);
  });
});

describe("renderMarkdown formatting", () => {
  it("joins soft-wrapped paragraph lines instead of inserting hard breaks", () => {
    const html = renderMarkdown("This sentence was\nhard-wrapped by the model.");
    expect(html).toBe("<p>This sentence was\nhard-wrapped by the model.</p>\n");
    expect(html).not.toContain("<br");
  });

  it("keeps lazy continuation lines inside their list item", () => {
    const dom = toDom("1. First item that\ncontinues here\n2. Second");
    expect(dom.querySelectorAll("ol")).toHaveLength(1);
    expect(dom.querySelectorAll("li")).toHaveLength(2);
    expect(dom.querySelector("p")).toBeNull();
    expect(dom.querySelector("li")?.textContent).toContain("continues here");
  });

  it("renders emphasis containing stray asterisks", () => {
    const dom = toDom("**3 × 10 * slow** and *each side*");
    expect(dom.querySelector("strong")?.textContent).toBe("3 × 10 * slow");
    expect(dom.querySelector("em")?.textContent).toBe("each side");
  });

  it("leaves snake_case identifiers and filenames alone", () => {
    const dom = toDom("use search_local_knowledge with data/rehab.db");
    expect(dom.querySelector("em, a")).toBeNull();
  });

  it("handles fenced code, formatted links, escaped brackets, and tables", () => {
    const dom = toDom("```python example\nprint('hi')\n```\n\nAfter code **prose**.");
    expect(dom.querySelector("pre code")?.textContent).toBe("print('hi')\n");
    expect(dom.querySelector("p strong")?.textContent).toBe("prose");

    const link = toDom("[**bold** and `code`](https://example.com)").querySelector("a");
    expect(link?.querySelector("strong")?.textContent).toBe("bold");
    expect(link?.querySelector("code")?.textContent).toBe("code");

    expect(toDom("[E3 Rehab \\[Part 1\\]](https://example.com)").textContent?.trim()).toBe(
      "E3 Rehab [Part 1]",
    );

    const table = toDom(
      ["| Exercise | Cue |", "| --- | --- |", "| A \\| B | Keep `steady` |"].join("\n"),
    );
    expect(table.querySelector(".table-wrap > table")).not.toBeNull();
    const cells = [...table.querySelectorAll("td")].map((td) => td.textContent);
    expect(cells).toEqual(["A | B", "Keep steady"]);
  });

  it("preserves balanced parentheses in URLs", () => {
    const wiki = toDom("[Tendon](https://en.wikipedia.org/wiki/Tendon_(anatomy))").querySelector(
      "a",
    );
    expect(wiki?.getAttribute("href")).toBe("https://en.wikipedia.org/wiki/Tendon_(anatomy)");

    const doi = toDom("[Paper](https://doi.org/10.1002/(SICI)1097-0142)").querySelector("a");
    expect(doi?.getAttribute("href")).toBe("https://doi.org/10.1002/(SICI)1097-0142");
  });

  it("renders nested and loose ordered lists accurately", () => {
    const nested = toDom(
      [
        "1. **Stage 1: Isometrics**",
        "   - Used for pain relief.",
        "   - Holds at ~60 deg.",
        "2. **Stage 2: HSR**",
        "   - Progressive heavy slow loading.",
        "3. **Stage 3: Plyometrics**",
        "   - Energy storage drills.",
      ].join("\n"),
    );
    expect(nested.querySelectorAll("ol")).toHaveLength(1);
    expect(nested.querySelectorAll("ol > li > ul")).toHaveLength(3);

    const loose = toDom("1. First\n\n2. Second\n\n3. Third");
    expect(loose.querySelectorAll("ol")).toHaveLength(1);
    expect(loose.querySelectorAll("li")).toHaveLength(3);

    expect(toDom("3. Third\n4. Fourth").querySelector("ol")?.getAttribute("start")).toBe("3");

    const deep = toDom("1. Outer\n   - Mid\n     1. Inner A\n     2. Inner B\n2. Outer 2");
    expect(deep.querySelectorAll("ol > li > ul > li > ol > li")).toHaveLength(2);
    expect(deep.querySelectorAll(":scope > ol > li")).toHaveLength(2);
  });
});
