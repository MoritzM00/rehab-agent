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

    // Unordered or ordered lists
    const ulMatch = line.match(/^(\s*)[-*+]\s+(.*)$/);
    const olMatch = line.match(/^(\s*)\d+[.)]\s+(.*)$/);
    if (ulMatch || olMatch) {
      const tag = ulMatch ? "ul" : "ol";
      const pattern = ulMatch ? /^(\s*)[-*+]\s+(.*)$/ : /^(\s*)\d+[.)]\s+(.*)$/;
      const items = [];
      while (i < lines.length) {
        const m = lines[i].match(pattern);
        if (!m) break;
        const itemLines = [m[2]];
        i += 1;
        while (
          i < lines.length &&
          lines[i].trim() &&
          /^\s{2,}/.test(lines[i]) &&
          !lines[i].match(/^(\s*)[-*+]\s+/) &&
          !lines[i].match(/^(\s*)\d+[.)]\s+/)
        ) {
          itemLines.push(lines[i].trim());
          i += 1;
        }
        items.push(`<li>${renderInline(itemLines.join(" "))}</li>`);
      }
      out.push(`<${tag}>${items.join("")}</${tag}>`);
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
