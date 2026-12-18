/**
 * CommonMark + GFM-table Markdown renderer for rehab-agent responses, built on markdown-it.
 *
 * Safety model:
 * - Raw HTML is never passed through (`html: false`); it is rendered as escaped text.
 * - Links (explicit, autolinks, and linkified bare URLs) only allow http:, https:, and mailto:.
 * - Images are rendered as plain links instead of <img> so stored content cannot embed media.
 */

import markdownit, { type MarkdownIt, type RendererRule } from "markdown-it";

const ALLOWED_LINK_RE = /^(?:https?:\/\/|mailto:)/i;
// Generous cap: markdown-it silently drops content nested deeper than this.
const MAX_NESTING = 100;

function createRenderer(): MarkdownIt {
  const md = markdownit("commonmark", {
    html: false,
    linkify: true,
    breaks: false,
    typographer: false,
    maxNesting: MAX_NESTING,
  });
  md.enable(["table", "strikethrough", "linkify"]);
  // Only autolink explicit URLs (https://..., www. is skipped) so filenames like rehab.db stay text.
  md.linkify.set({ fuzzyLink: false, fuzzyEmail: false, fuzzyIP: false });

  md.validateLink = (url: string): boolean => ALLOWED_LINK_RE.test(url.trim());

  const defaultLinkOpen: RendererRule =
    md.renderer.rules.link_open ??
    ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options));
  md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
    const token = tokens[idx];
    if (token) {
      token.attrSet("target", "_blank");
      token.attrSet("rel", "noopener noreferrer");
    }
    return defaultLinkOpen(tokens, idx, options, env, self);
  };

  // Render images as safe outbound links (alt text as label) rather than embedding them.
  md.renderer.rules.image = (tokens, idx) => {
    const token = tokens[idx];
    if (!token) return "";
    const src = String(token.attrGet("src") ?? "");
    const label = md.utils.escapeHtml(token.content || src);
    if (!ALLOWED_LINK_RE.test(src)) return label;
    return `<a href="${md.utils.escapeHtml(src)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  };

  // Wrap tables so wide tables scroll horizontally instead of squeezing their columns.
  md.renderer.rules.table_open = () => '<div class="table-wrap"><table>\n';
  md.renderer.rules.table_close = () => "</table></div>\n";

  return md;
}

const renderer = createRenderer();

export function renderMarkdown(source: string): string {
  if (!source) return "";
  return renderer.render(String(source));
}
