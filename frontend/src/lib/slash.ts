import type { SessionSummary, SlashCommandInfo } from "../types/api.ts";

export interface SlashMatch {
  label: string;
  argHint: string;
  description: string;
  insertText: string;
  autoSubmit: boolean;
}

export interface SlashMatchContext {
  commands: readonly SlashCommandInfo[];
  kbSlugs: readonly string[];
  exerciseSlugs: readonly string[];
  sessions: readonly SessionSummary[];
}

export function computeSlashMatches(rawValue: string, ctx: SlashMatchContext): SlashMatch[] {
  if (!rawValue.startsWith("/") || rawValue.includes("\n")) return [];

  const spaceIdx = rawValue.indexOf(" ");
  if (spaceIdx === -1) {
    const query = rawValue.toLowerCase();
    return ctx.commands
      .filter((c) => c.name.startsWith(query))
      .map((c) => ({
        label: c.name,
        argHint: c.arg_hint || "",
        description: c.description || "",
        insertText: c.arg_hint ? `${c.name} ` : c.name,
        autoSubmit: !c.arg_hint,
      }));
  }

  const cmd = rawValue.slice(0, spaceIdx).toLowerCase();
  const argRaw = rawValue.slice(spaceIdx + 1);
  const argQuery = argRaw.trim().toLowerCase();

  if (cmd === "/kb") {
    return ctx.kbSlugs
      .filter((slug) => slug.toLowerCase().includes(argQuery))
      .slice(0, 8)
      .map((slug) => ({
        label: `/kb ${slug}`,
        argHint: "",
        description: "Open Topic Knowledge Base",
        insertText: `/kb ${slug}`,
        autoSubmit: true,
      }));
  }

  if (cmd === "/exercises") {
    return ctx.exerciseSlugs
      .filter((slug) => slug.toLowerCase().includes(argQuery))
      .slice(0, 8)
      .map((slug) => ({
        label: `/exercises ${slug}`,
        argHint: "",
        description: "Open Exercise Card",
        insertText: `/exercises ${slug}`,
        autoSubmit: true,
      }));
  }

  if (cmd === "/resume") {
    return ctx.sessions
      .filter((s) => s.session_id.toLowerCase().includes(argQuery))
      .slice(0, 8)
      .map((s) => ({
        label: `/resume ${s.session_id}`,
        argHint: "",
        description: s.preview || `${s.message_count || 0} messages`,
        insertText: `/resume ${s.session_id}`,
        autoSubmit: true,
      }));
  }

  if (cmd === "/channels" && !argRaw.trimStart().includes(" ")) {
    const subs = [
      { sub: "list", hint: "", desc: "List trusted YouTube channels", auto: true },
      {
        sub: "add",
        hint: "<name> [@handle]",
        desc: "Add or update a trusted channel",
        auto: false,
      },
      { sub: "remove", hint: "<name|@handle>", desc: "Remove a trusted channel", auto: false },
    ] as const;
    return subs
      .filter((item) => item.sub.startsWith(argQuery))
      .map((item) => ({
        label: `/channels ${item.sub}`,
        argHint: item.hint,
        description: item.desc,
        insertText: item.auto ? `/channels ${item.sub}` : `/channels ${item.sub} `,
        autoSubmit: item.auto,
      }));
  }

  return [];
}

export function isExactSlashMatch(inputValue: string, selected: SlashMatch): boolean {
  const current = inputValue.trim().toLowerCase();
  return (
    current === selected.label.toLowerCase() || current === selected.insertText.trim().toLowerCase()
  );
}
