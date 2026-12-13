// Isolated compatibility experiment. Not a production Markdown parser.
const marker = /[ \t]+<!-- sp:task:([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}) -->[ \t]*$/;
const taskPattern = /^(\s*)(?:[-*]\s*\[([ xX])\]|([☐☑]))\s+(.+)$/u;
const tags = /(?<![\p{L}\p{N}_.+-])@([A-Za-z0-9_]+)/gu;
const due = /<([0-9]{4}-[0-9]{2}-[0-9]{2})/g;
const start = />[0-9]{4}-[0-9]{2}-[0-9]{2}/g;
const priority = /!{1,3}/g;

export function splitIdentity(line) {
  const matches = [...line.matchAll(/<!--\s*sp:task:/g)];
  if (!matches.length) return {line, uuid: null};
  const match = line.match(marker);
  if (matches.length !== 1 || !match || !taskPattern.test(line.slice(0, match.index))) {
    throw new Error("ambiguous or malformed task marker");
  }
  return {line: line.slice(0, match.index), uuid: match[1]};
}

export function project(path, markdown, {identities = false} = {}) {
  const stack = [], tasks = [], seen = new Set();
  for (const [offset, raw] of markdown.split(/\r\n|\n|\r/).entries()) {
    if (!taskPattern.test(raw)) continue;
    const {line, uuid} = identities ? splitIdentity(raw) : {line: raw, uuid: null};
    const [, indent, state, symbol, body] = line.match(taskPattern);
    const width = [...indent].reduce((sum, c) => sum + (c === "\t" ? 4 : 1), 0);
    while (stack.length && stack.at(-1).width >= width) stack.pop();
    const parent = stack.at(-1)?.task;
    const urls = [...body.matchAll(/https?:\/\/[^\s<>"'\])]+/g)];
    const own = [...body.matchAll(tags)].filter(m => !urls.some(
      u => u.index <= m.index && m.index < u.index + u[0].length)).map(m => m[1]);
    const id = uuid ?? `${path}:${offset + 1}`;
    if (seen.has(id)) throw new Error("duplicate task ID");
    seen.add(id);
    const task = {
      id, line: offset + 1,
      text: body.replace(tags, " ").replace(due, " ").replace(start, " ").replace(priority, " ").replace(/\s{2,}/g, " ").trim(),
      status: state?.toLowerCase() === "x" || symbol === "☑" ? "done" : "todo",
      priority: Math.max(0, ...[...body.matchAll(priority)].map(m => m[0].length)) || parent?.priority || 0,
      due: [...body.matchAll(due)][0]?.[1] ?? parent?.due ?? null,
      start: [...body.matchAll(start)][0]?.[0].slice(1) ?? null,
      tags: [...new Set([...(parent?.tags ?? []), ...own])].sort(),
      parent: parent?.id ?? null,
      level: stack.length,
    };
    tasks.push(task);
    stack.push({width, task});
  }
  const children = new Map();
  for (const task of tasks) {
    if (task.parent) children.set(task.parent, [...(children.get(task.parent) ?? []), task]);
  }
  const hasOpen = t => (children.get(t.id) ?? []).some(c => c.status !== "done" || hasOpen(c));
  for (const task of tasks) task.actionable = task.status !== "done" && !hasOpen(task);
  return tasks;
}
