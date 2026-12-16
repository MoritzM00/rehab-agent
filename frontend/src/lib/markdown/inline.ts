/**
 * Inline Markdown formatting with strict HTML escaping and URL scheme allowlisting.
 */

export function escapeHtml(text: string): string {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function unescapeHtmlEntities(text: string): string {
  return String(text)
    .replace(/&#39;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");
}

function sanitizeUrl(rawUrl: string, sentinel = ""): string | null {
  const trimmed = String(rawUrl || "").trim();
  // biome-ignore lint/suspicious/noControlCharactersInRegex: intentional ASCII control-char rejection for URL safety
  if (!trimmed || /[\u0000-\u001f\u007f\s]/.test(trimmed)) {
    return null;
  }
  if (sentinel && trimmed.includes(sentinel)) {
    return null;
  }
  if (/^(https?:\/\/|mailto:)/i.test(trimmed)) {
    return trimmed;
  }
  return null;
}

function formatInlineEmphasis(escapedText: string): string {
  let text = escapedText;
  text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/__([^_]+)__/g, "<strong>$1</strong>");
  text = text.replace(/(^|[^\w*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
  text = text.replace(/(^|[^\w_])_([^_\n]+)_(?!_)/g, "$1<em>$2</em>");
  text = text.replace(/~~([^~]+)~~/g, "<del>$1</del>");
  return text;
}

function replaceMarkdownLinks(text: string, sentinel: string, links: string[]): string {
  let out = "";
  let i = 0;
  const n = text.length;

  while (i < n) {
    if (text[i] !== "[") {
      out += text[i] ?? "";
      i += 1;
      continue;
    }

    // Scan link label linearly without backtracking.
    let j = i + 1;
    let foundCloseBracket = -1;
    while (j < n && text[j] !== "\n") {
      if (text[j] === "\\" && j + 1 < n && (text[j + 1] === "[" || text[j + 1] === "]")) {
        j += 2;
        continue;
      }
      if (text[j] === "]") {
        foundCloseBracket = j;
        break;
      }
      j += 1;
    }

    if (
      foundCloseBracket === -1 ||
      foundCloseBracket === i + 1 ||
      text[foundCloseBracket + 1] !== "("
    ) {
      out += text[i] ?? "";
      i += 1;
      continue;
    }

    // Scan URL supporting balanced parentheses (e.g., SICI DOIs and Wikipedia links).
    let k = foundCloseBracket + 2;
    let parenDepth = 0;
    let foundCloseParen = -1;
    while (k < n) {
      const ch = text[k] ?? "";
      if (ch === "\n" || /\s/.test(ch)) {
        break;
      }
      if (ch === "(") {
        parenDepth += 1;
      } else if (ch === ")") {
        if (parenDepth === 0) {
          foundCloseParen = k;
          break;
        }
        parenDepth -= 1;
      }
      k += 1;
    }

    if (foundCloseParen === -1 || foundCloseParen === foundCloseBracket + 2) {
      out += text[i] ?? "";
      i += 1;
      continue;
    }

    const rawLabel = text.slice(i + 1, foundCloseBracket);
    const href = text.slice(foundCloseBracket + 2, foundCloseParen);
    const cleanLabel = rawLabel.replace(/\\([[\]])/g, "$1");
    const formattedLabel = formatInlineEmphasis(cleanLabel);
    const decodedHref = unescapeHtmlEntities(href);
    const safe = sanitizeUrl(decodedHref, sentinel);
    if (!safe) {
      out += formattedLabel;
    } else {
      const idx = links.length;
      links.push(
        `<a href="${escapeHtml(safe)}" target="_blank" rel="noopener noreferrer">${formattedLabel}</a>`,
      );
      out += `${sentinel}LINK${idx}${sentinel}`;
    }
    i = foundCloseParen + 1;
  }

  return out;
}

function makeSentinel(text: string): string {
  let token = "\uE000";
  while (text.includes(token)) {
    token += "X";
  }
  return token;
}

export function renderInline(raw: string): string {
  const codeSpans: string[] = [];
  let text = escapeHtml(raw);
  const sentinel = makeSentinel(text);

  // Extract inline code first so formatting inside backticks is preserved literally.
  text = text.replace(/`([^`]+)`/g, (_match: string, code: string) => {
    const idx = codeSpans.length;
    codeSpans.push(`<code>${code}</code>`);
    return `${sentinel}CODE${idx}${sentinel}`;
  });

  // Markdown links: [label](url), linear-time scan with escaped brackets and balanced parens.
  const links: string[] = [];
  text = replaceMarkdownLinks(text, sentinel, links);

  // Bare http(s) autolinks (stop before HTML entities like &gt;, &quot;, &#39;).
  text = text.replace(
    /(^|[\s(]|&lt;|&quot;|&#39;)((?:https?:\/\/)(?:(?!&(?:lt|gt|quot|#39);)[^\s<])+)/g,
    (_match: string, prefix: string, rawHref: string) => {
      let href = rawHref;
      let trailing = "";
      while (href.length > 0) {
        const last = href[href.length - 1] ?? "";
        if (/[.,;:!?]/.test(last)) {
          trailing = last + trailing;
          href = href.slice(0, -1);
          continue;
        }
        if (last === ")") {
          const opens = (href.match(/\(/g) ?? []).length;
          const closes = (href.match(/\)/g) ?? []).length;
          if (closes > opens) {
            trailing = last + trailing;
            href = href.slice(0, -1);
            continue;
          }
        }
        break;
      }
      const decodedHref = unescapeHtmlEntities(href);
      const safe = sanitizeUrl(decodedHref, sentinel);
      if (!safe) {
        return `${prefix}${rawHref}`;
      }
      const idx = links.length;
      links.push(
        `<a href="${escapeHtml(safe)}" target="_blank" rel="noopener noreferrer">${href}</a>`,
      );
      return `${prefix}${sentinel}LINK${idx}${sentinel}${trailing}`;
    },
  );

  // Bold, italic, strikethrough
  text = formatInlineEmphasis(text);

  // Restore links first, then inline code spans (so code inside link labels works too).
  const linkRe = new RegExp(`${sentinel}LINK(\\d+)${sentinel}`, "g");
  const codeRe = new RegExp(`${sentinel}CODE(\\d+)${sentinel}`, "g");
  text = text.replace(linkRe, (_m: string, idxStr: string) => links[Number(idxStr)] ?? "");
  text = text.replace(codeRe, (_m: string, idxStr: string) => codeSpans[Number(idxStr)] ?? "");
  return text;
}
