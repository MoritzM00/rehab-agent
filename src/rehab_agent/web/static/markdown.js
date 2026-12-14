/**
 * Zero-dependency, XSS-safe Markdown renderer tailored for rehab-agent responses.
 * Raw HTML is escaped before any Markdown transform runs, and links only allow
 * http:, https:, and mailto: URLs.
 */

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function sanitizeUrl(rawUrl) {
  const trimmed = String(rawUrl || "").trim();
  if (/^(https?:\/\/|mailto:)/i.test(trimmed)) {
    return trimmed;
  }
  return null;
}

function renderInline(raw) {
  const codeSpans = [];
  let text = escapeHtml(raw);

  // Extract inline code first so formatting inside backticks is preserved literally.
  text = text.replace(/`([^`]+)`/g, (_match, code) => {
    const idx = codeSpans.length;
    codeSpans.push(`<code>${code}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });

  // Markdown links: [label](url)
  const links = [];
  text = text.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_match, label, href) => {
    const unescapedHref = href.replace(/&amp;/g, "&");
    const safe = sanitizeUrl(unescapedHref);
    if (!safe) {
      return label;
    }
    const idx = links.length;
    links.push(
      `<a href="${escapeHtml(safe)}" target="_blank" rel="noopener noreferrer">${label}</a>`
    );
    return `\u0000LINK${idx}\u0000`;
  });

  // Bare http(s) autolinks
  text = text.replace(
    /(^|[\s(])((?:https?:\/\/)[^\s<)]+[^\s<).,;:!?"'])/g,
    (_match, prefix, href) => {
      const unescapedHref = href.replace(/&amp;/g, "&");
      const safe = sanitizeUrl(unescapedHref);
      if (!safe) {
        return `${prefix}${href}`;
      }
      const idx = links.length;
      links.push(
        `<a href="${escapeHtml(safe)}" target="_blank" rel="noopener noreferrer">${href}</a>`
      );
      return `${prefix}\u0000LINK${idx}\u0000`;
    }
  );

  // Bold, italic, strikethrough
  text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/__([^_]+)__/g, "<strong>$1</strong>");
  text = text.replace(/(^|[^\w*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
  text = text.replace(/(^|[^\w_])_([^_\n]+)_(?!_)/g, "$1<em>$2</em>");
  text = text.replace(/~~([^~]+)~~/g, "<del>$1</del>");

  // Restore links and inline code spans
  text = text.replace(/\u0000LINK(\d+)\u0000/g, (_m, i) => links[Number(i)] || "");
  text = text.replace(/\u0000CODE(\d+)\u0000/g, (_m, i) => codeSpans[Number(i)] || "");
  return text;
}

function splitTableRow(line) {
  let trimmed = line.trim();
  if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
  if (trimmed.endsWith("|")) trimmed = trimmed.slice(0, -1);
  return trimmed.split("|").map((cell) => cell.trim());
}

function isTableSeparator(line) {
  const cells = splitTableRow(line);
  return cells.length > 0 && cells.every((c) => /^:?-{3,}:?$/.test(c));
}

const LIST_ITEM_RE = /^([ \t]*)(?:([-*+])|(\d+)[.)])\s+(.*)$/;

function getLineIndent(line) {
  const m = line.match(/^([ \t]*)/);
  return m ? m[1].replace(/\t/g, "  ").length : 0;
}

function matchListItem(line) {
  const m = line.match(LIST_ITEM_RE);
  if (!m) return null;
  const indent = m[1].replace(/\t/g, "  ").length;
  if (m[3] !== undefined) {
    return { indent, type: "ol", start: Number(m[3]), content: m[4] };
  }
  return { indent, type: "ul", start: null, content: m[4] };
}

function dedentLines(rawLines) {
  let minIndent = Infinity;
  for (const l of rawLines) {
    if (!l.trim()) continue;
    const ind = getLineIndent(l);
    if (ind < minIndent) minIndent = ind;
  }
  if (!Number.isFinite(minIndent) || minIndent === 0) {
    return rawLines;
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

function parseList(lines, startIndex) {
  const first = matchListItem(lines[startIndex]);
  const tag = first.type;
  const baseIndent = first.indent;
  const startNum = first.start;
  const items = [];
  let i = startIndex;

  while (i < lines.length) {
    const m = matchListItem(lines[i]);
    if (!m || m.type !== tag || m.indent !== baseIndent) {
      break;
    }

    const leadLines = [m.content];
    const nestedLines = [];
    let collectingNested = false;
    i += 1;

    while (i < lines.length) {
      const cur = lines[i];

      if (!cur.trim()) {
        let look = i;
        while (look < lines.length && !lines[look].trim()) {
          look += 1;
        }
        if (look >= lines.length) {
          i = look;
          break;
        }
        const nextLine = lines[look];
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
      const nestedHtml = renderMarkdown(dedentLines(nestedLines).join("\n"));
      items.push(`<li>${leadHtml}${nestedHtml}</li>`);
    } else {
      items.push(`<li>${leadHtml}</li>`);
    }
  }

  const startAttr =
    tag === "ol" && startNum != null && startNum !== 1 ? ` start="${startNum}"` : "";
  return { html: `<${tag}${startAttr}>${items.join("")}</${tag}>`, nextIndex: i };
}

function isBlockStart(line, nextLine) {
  const trimmed = line.trim();
  if (!trimmed) return true;
  if (/^```/.test(trimmed)) return true;
  if (/^#{1,6}\s+/.test(trimmed)) return true;
  if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) return true;
  if (/^>\s?/.test(trimmed)) return true;
  if (/^\s*[-*+]\s+/.test(line)) return true;
  if (/^\s*\d+[.)]\s+/.test(line)) return true;
  if (trimmed.includes("|") && nextLine && isTableSeparator(nextLine)) return true;
  return false;
}

export function renderMarkdown(source) {
  if (!source) return "";
  const lines = String(source).replace(/\r\n?/g, "\n").split("\n");
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Fenced code blocks
    const fenceMatch = trimmed.match(/^```([\w-]*)\s*$/);
    if (fenceMatch) {
      const codeLines = [];
      i += 1;
      while (i < lines.length && !/^```\s*$/.test(lines[i].trim())) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      out.push(`<pre><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
      continue;
    }

    // Headings
    const headingMatch = trimmed.match(/^(#{1,6})\s+(.*)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      out.push(`<h${level}>${renderInline(headingMatch[2])}</h${level}>`);
      i += 1;
      continue;
    }

    // Horizontal rule
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      out.push("<hr />");
      i += 1;
      continue;
    }

    // Blockquote
    if (/^>\s?/.test(trimmed)) {
      const quoteLines = [];
      while (i < lines.length && /^>\s?/.test(lines[i].trim())) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i += 1;
      }
      out.push(`<blockquote>${renderMarkdown(quoteLines.join("\n"))}</blockquote>`);
      continue;
    }

    // GFM Table
    if (trimmed.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headers = splitTableRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        rows.push(splitTableRow(lines[i]));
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
                  .map((_h, idx) => `<td>${renderInline(r[idx] || "")}</td>`)
                  .join("")}</tr>`
            )
            .join("")}</tbody>`
        : "";
      out.push(`<div class="table-wrap"><table>${thead}${tbody}</table></div>`);
      continue;
    }

    // Unordered or ordered lists (including nested and loose lists)
    if (matchListItem(line)) {
      const { html, nextIndex } = parseList(lines, i);
      out.push(html);
      i = nextIndex;
      continue;
    }

    // Paragraph
    const paraLines = [trimmed];
    i += 1;
    while (i < lines.length && !isBlockStart(lines[i], lines[i + 1])) {
      paraLines.push(lines[i].trim());
      i += 1;
    }
    out.push(`<p>${renderInline(paraLines.join("\n")).replace(/\n/g, "<br />")}</p>`);
  }

  return out.join("\n");
}
