/**
 * Zero-dependency, XSS-safe Markdown renderer tailored for rehab-agent responses.
 * Raw HTML is escaped before any Markdown transform runs, and links only allow
 * http:, https:, and mailto: URLs.
 */

import { escapeHtml, renderInline } from "./inline.ts";

const MAX_MARKDOWN_DEPTH = 12;
const FENCE_OPEN_RE = /^```([^`]*)$/;
const LIST_ITEM_RE = /^([ \t]*)(?:([-*+])|(\d+)[.)])\s+(.*)$/;

interface ListItemMatch {
  indent: number;
  type: "ul" | "ol";
  start: number | null;
  content: string;
}

function splitTableRow(line: string): string[] {
  let trimmed = line.trim();
  if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
  if (trimmed.endsWith("|") && !trimmed.endsWith("\\|")) {
    trimmed = trimmed.slice(0, -1);
  }
  const cells: string[] = [];
  let current = "";
  let inCode = false;
  for (let i = 0; i < trimmed.length; i += 1) {
    const ch = trimmed[i] ?? "";
    if (ch === "\\" && !inCode && i + 1 < trimmed.length && trimmed[i + 1] === "|") {
      current += "|";
      i += 1;
      continue;
    }
    if (ch === "`") {
      inCode = !inCode;
      current += ch;
      continue;
    }
    if (ch === "|" && !inCode) {
      cells.push(current.trim());
      current = "";
      continue;
    }
    current += ch;
  }
  cells.push(current.trim());
  return cells;
}

function isTableSeparator(line: string): boolean {
  const cells = splitTableRow(line);
  return cells.length > 0 && cells.every((c) => /^:?-{3,}:?$/.test(c));
}

function getLineIndent(line: string): number {
  const m = line.match(/^([ \t]*)/);
  return m?.[1] ? m[1].replace(/\t/g, "  ").length : 0;
}

function matchListItem(line: string): ListItemMatch | null {
  const m = line.match(LIST_ITEM_RE);
  if (!m) return null;
  const indent = (m[1] ?? "").replace(/\t/g, "  ").length;
  const content = m[4] ?? "";
  if (m[3] !== undefined) {
    return { indent, type: "ol", start: Number(m[3]), content };
  }
  return { indent, type: "ul", start: null, content };
}

function dedentLines(rawLines: readonly string[]): string[] {
  let minIndent = Number.POSITIVE_INFINITY;
  for (const l of rawLines) {
    if (!l.trim()) continue;
    const ind = getLineIndent(l);
    if (ind < minIndent) minIndent = ind;
  }
  if (!Number.isFinite(minIndent) || minIndent === 0) {
    return [...rawLines];
  }
  return rawLines.map((l) => {
    if (!l.trim()) return "";
    let removed = 0;
    let idx = 0;
    while (idx < l.length && removed < minIndent) {
      if (l[idx] === "\t") {
        removed += 2;
      } else if (l[idx] === " ") {
        removed += 1;
      } else {
        break;
      }
      idx += 1;
    }
    return l.slice(idx);
  });
}

function isBlockStart(line: string, nextLine: string | undefined): boolean {
  const trimmed = line.trim();
  if (!trimmed) return true;
  if (FENCE_OPEN_RE.test(trimmed)) return true;
  if (/^#{1,6}\s+/.test(trimmed)) return true;
  if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) return true;
  if (/^>\s?/.test(trimmed)) return true;
  if (/^\s*[-*+]\s+/.test(line)) return true;
  if (/^\s*\d+[.)]\s+/.test(line)) return true;
  if (trimmed.includes("|") && nextLine !== undefined && isTableSeparator(nextLine)) return true;
  return false;
}

function parseList(
  lines: readonly string[],
  startIndex: number,
  depth: number,
): { html: string; nextIndex: number } {
  const firstLine = lines[startIndex] ?? "";
  const first = matchListItem(firstLine);
  if (!first) {
    return { html: "", nextIndex: startIndex + 1 };
  }
  const tag = first.type;
  const baseIndent = first.indent;
  const startNum = first.start;
  const items: string[] = [];
  let i = startIndex;

  while (i < lines.length) {
    const line = lines[i] ?? "";
    const m = matchListItem(line);
    if (!m || m.type !== tag || m.indent !== baseIndent) {
      break;
    }

    const leadLines = [m.content];
    const nestedLines: string[] = [];
    let collectingNested = false;
    i += 1;

    while (i < lines.length) {
      const cur = lines[i] ?? "";

      if (!cur.trim()) {
        let look = i;
        while (look < lines.length && !(lines[look] ?? "").trim()) {
          look += 1;
        }
        if (look >= lines.length) {
          i = look;
          break;
        }
        const nextLine = lines[look] ?? "";
        const nextIndent = getLineIndent(nextLine);
        if (nextIndent > baseIndent) {
          collectingNested = true;
          nestedLines.push("");
          i = look;
          continue;
        }
        const nextItem = matchListItem(nextLine);
        if (nextItem && nextItem.type === tag && nextItem.indent === baseIndent) {
          i = look;
          break;
        }
        break;
      }

      const curIndent = getLineIndent(cur);
      if (curIndent > baseIndent) {
        const curItem = matchListItem(cur);
        if (collectingNested || curItem || isBlockStart(cur, lines[i + 1])) {
          collectingNested = true;
          nestedLines.push(cur);
        } else {
          leadLines.push(cur.trim());
        }
        i += 1;
        continue;
      }

      break;
    }

    const leadHtml = renderInline(leadLines.join(" "));
    if (nestedLines.length > 0) {
      const nestedHtml = renderMarkdown(dedentLines(nestedLines).join("\n"), depth + 1);
      items.push(`<li>${leadHtml}${nestedHtml}</li>`);
    } else {
      items.push(`<li>${leadHtml}</li>`);
    }
  }

  const startAttr =
    tag === "ol" && startNum != null && startNum !== 1 ? ` start="${startNum}"` : "";
  return { html: `<${tag}${startAttr}>${items.join("")}</${tag}>`, nextIndex: i };
}

export function renderMarkdown(source: string, depth = 0): string {
  if (!source) return "";
  const normalized = String(source).replace(/\r\n?/g, "\n");
  if (depth >= MAX_MARKDOWN_DEPTH) {
    const plain = normalized.trim();
    return plain ? `<p>${renderInline(plain).replace(/\n/g, "<br />")}</p>` : "";
  }

  const lines = normalized.split("\n");
  const out: string[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i] ?? "";
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    const fenceMatch = trimmed.match(FENCE_OPEN_RE);
    if (fenceMatch) {
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !/^```\s*$/.test((lines[i] ?? "").trim())) {
        codeLines.push(lines[i] ?? "");
        i += 1;
      }
      if (i < lines.length) i += 1;
      out.push(`<pre><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
      continue;
    }

    const headingMatch = trimmed.match(/^(#{1,6})\s+(.*)$/);
    if (headingMatch) {
      const level = (headingMatch[1] ?? "#").length;
      out.push(`<h${level}>${renderInline(headingMatch[2] ?? "")}</h${level}>`);
      i += 1;
      continue;
    }

    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      out.push("<hr />");
      i += 1;
      continue;
    }

    if (/^>\s?/.test(trimmed)) {
      const quoteLines: string[] = [];
      while (i < lines.length && /^>\s?/.test((lines[i] ?? "").trim())) {
        quoteLines.push((lines[i] ?? "").trim().replace(/^>\s?/, ""));
        i += 1;
      }
      out.push(`<blockquote>${renderMarkdown(quoteLines.join("\n"), depth + 1)}</blockquote>`);
      continue;
    }

    const nextLine = lines[i + 1];
    if (trimmed.includes("|") && nextLine !== undefined && isTableSeparator(nextLine)) {
      const headers = splitTableRow(line);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length) {
        const rowLine = lines[i] ?? "";
        if (!rowLine.trim() || !rowLine.includes("|")) break;
        rows.push(splitTableRow(rowLine));
        i += 1;
      }
      const thead = `<thead><tr>${headers
        .map((h) => `<th>${renderInline(h)}</th>`)
        .join("")}</tr></thead>`;
      const tbody = rows.length
        ? `<tbody>${rows
            .map(
              (r) =>
                `<tr>${headers
                  .map((_h, idx) => `<td>${renderInline(r[idx] ?? "")}</td>`)
                  .join("")}</tr>`,
            )
            .join("")}</tbody>`
        : "";
      out.push(`<div class="table-wrap"><table>${thead}${tbody}</table></div>`);
      continue;
    }

    if (matchListItem(line)) {
      const { html, nextIndex } = parseList(lines, i, depth);
      out.push(html);
      i = nextIndex;
      continue;
    }

    const paraLines = [trimmed];
    i += 1;
    while (i < lines.length && !isBlockStart(lines[i] ?? "", lines[i + 1])) {
      paraLines.push((lines[i] ?? "").trim());
      i += 1;
    }
    out.push(`<p>${renderInline(paraLines.join("\n")).replace(/\n/g, "<br />")}</p>`);
  }

  return out.join("\n");
}
