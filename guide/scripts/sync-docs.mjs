// Copies the repo's own docs into the guide, so they have one source.
//
//   ../docs/agent-guide.md  -> src/content/docs/agents/agent-guide.md
//   ../docs/providers.md    -> src/content/docs/agents/providers.md
//   ../docs/operations.md   -> src/content/docs/operations/running.md
//   ../scripts/dashboard_spec.py -> src/content/docs/reference/widgets.md
//   labmon --help                -> src/content/docs/reference/commands.md
//
// The copies are Markdown, generated and git-ignored: edit the files in ../docs or
// ../scripts. `npm run build` and `npm run dev` run this first.
import { execFileSync } from 'node:child_process';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const guide = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repo = resolve(guide, '..');
const out = join(guide, 'src/content/docs');
const github = 'https://github.com/FakeZhiyuanLi/LabMon';

const pages = [
	{ from: 'docs/agent-guide.md', to: 'agents/agent-guide.md' },
	{ from: 'docs/providers.md', to: 'agents/providers.md' },
	{ from: 'docs/operations.md', to: 'operations/running.md' },
];

// Where a link to another repo file goes in the guide.
const routes = {
	'agent-guide.md': '/agents/agent-guide/',
	'providers.md': '/agents/providers/',
	'operations.md': '/operations/running/',
	'../README.md#security-model': '/reference/security/',
};

function rewriteLink(target) {
	if (/^(https?:|mailto:|#)/.test(target)) return target;
	if (routes[target]) return routes[target];
	const [path, hash] = target.split('#');
	if (routes[path]) return routes[path] + (hash ? `#${hash}` : '');
	// Any other file in the repo: link to it on GitHub.
	const file = path.replace(/^\.\.\//, '').replace(/^\.\//, '');
	const inDocs = path.startsWith('../') ? file : `docs/${file}`;
	return `${github}/blob/main/${inDocs}${hash ? `#${hash}` : ''}`;
}

function convert({ from, to }) {
	const source = readFileSync(join(repo, from), 'utf8');
	const lines = source.split('\n');
	const h1 = lines.findIndex((line) => line.startsWith('# '));
	if (h1 < 0) throw new Error(`${from} has no "# " title`);
	const title = lines[h1].slice(2).trim();
	const body = [...lines.slice(0, h1), ...lines.slice(h1 + 1)].join('\n').replace(/^\n+/, '');
	// Rewrite Markdown links, but not inside fenced code blocks.
	let fenced = false;
	const text = body
		.split('\n')
		.map((line) => {
			if (/^\s*```/.test(line)) fenced = !fenced;
			return fenced ? line : line.replace(/\]\(([^)\s]+)\)/g, (_, t) => `](${rewriteLink(t)})`);
		})
		.join('\n');
	const front = [
		'---',
		`title: ${JSON.stringify(title)}`,
		`editUrl: ${JSON.stringify(`${github}/edit/main/${from}`)}`,
		'---',
		'',
		`<!-- Generated from ${from} by scripts/sync-docs.mjs. Edit that file, not this one. -->`,
		'',
	].join('\n');
	const dest = join(out, to);
	mkdirSync(dirname(dest), { recursive: true });
	writeFileSync(dest, front + text);
}

function widgets() {
	const py = `
import json, sys
sys.path.insert(0, sys.argv[1])
import dashboard_spec as s
print(json.dumps({"catalog": s.CATALOG, "common": s.COMMON_OPTIONS, "pages": s.BUILTIN_PAGES,
                  "metrics": s.METRICS, "ranges": s.RANGES, "default_nav": s.DEFAULT_SPEC["nav"],
                  "limits": {"pages": s.MAX_PAGES, "widgets": s.MAX_WIDGETS, "list": s.MAX_LIST, "links": s.MAX_LINKS}}))
`;
	const spec = JSON.parse(execFileSync('python3', ['-I', '-c', py, join(repo, 'scripts')], { encoding: 'utf8' }));
	const cell = (s) => String(s).replace(/\|/g, '\\|').replace(/</g, '&lt;');
	const optionText = (name, o) => {
		const extra = [];
		if (o.required) extra.push('required');
		if (o.values) extra.push(`one of ${o.values.map((v) => `\`${v}\``).join(', ')}`);
		if (o.minimum !== undefined) extra.push(`${o.minimum} to ${o.maximum}`);
		return `\`${name}\`: ${cell(o.description)}${extra.length ? ` (${extra.join('; ')})` : ''}`;
	};
	const rows = Object.entries(spec.catalog).map(([type, w]) => {
		const opts = Object.entries(w.options).map(([n, o]) => optionText(n, o));
		return `| \`${type}\` | ${cell(w.description)} | ${opts.length ? opts.join('<br/>') : 'none'} |`;
	});
	const md = `---
title: Widgets and pages
description: Every widget, built-in page and metric that a dashboard layout can use.
editUrl: ${JSON.stringify(`${github}/edit/main/scripts/dashboard_spec.py`)}
---

<!-- Generated from scripts/dashboard_spec.py by scripts/sync-docs.mjs. -->

A dashboard layout (the *spec*) is a list of pages, each with a list of
widgets. This page lists everything a layout can use. It is built from the
same catalog that the hub checks layouts against, and that agents read with
\`labmon describe\`, so it is always in step with this version of LabMon.

## Built-in pages

These pages are always there. A layout can reorder them in \`nav\` or leave
them out; they stay reachable by link.

| Page | What it shows |
|---|---|
${Object.entries(spec.pages).map(([id, d]) => `| \`${id}\` | ${cell(d)} |`).join('\n')}

The default sidebar is ${spec.default_nav.map((p) => `\`${p}\``).join(', ')}.

## Widgets

Every widget also accepts ${Object.entries(spec.common).map(([n, o]) => optionText(n, o)).join('; ')}.
Two widgets in a row with \`"width": "half"\` share a line.

| Widget | What it shows | Options |
|---|---|---|
${rows.join('\n')}

## Metrics and ranges

\`metric-chart\` widgets (and the \`node_history\` tool) take one of these metrics:

| Metric | Meaning |
|---|---|
${Object.entries(spec.metrics).map(([id, d]) => `| \`${id}\` | ${cell(d)} |`).join('\n')}

Ranges: ${spec.ranges.map((r) => `\`${r}\``).join(', ')}. Ranges up to 24 hours use
every poll; 7 days and longer use hourly averages.

## Limits

A layout has at most ${spec.limits.pages} pages of its own and ${spec.limits.widgets} widgets per page.
A list widget shows at most ${spec.limits.list} rows, and a \`links\` widget holds at most
${spec.limits.links} links.

See [Edit the layout](/dashboard/layout/) for how a layout is changed, and
[Driving LabMon with an agent](/agents/agent-guide/#the-spec-in-one-example)
for a whole spec.
`;
	writeFileSync(join(out, 'reference/widgets.md'), md);
}

function commands() {
	const help = execFileSync('python3', [join(repo, 'scripts/labmon.py'), '--help'], { encoding: 'utf8' });
	const lines = help.split('\n');
	const start = lines.findIndex((l) => /^\S.*:$/.test(l) && !l.startsWith('usage'));
	const end = lines.findIndex((l, i) => i > start && /^(positional arguments|options|optional arguments):/.test(l));
	if (start < 0 || end < 0) throw new Error('labmon --help changed shape; update commands() in sync-docs.mjs');
	const cell = (s) => s.replace(/\|/g, '\\|').replace(/</g, '&lt;');
	const sections = [];
	for (const line of lines.slice(start, end)) {
		if (!line.trim()) continue;
		if (/^\S.*:$/.test(line)) {
			sections.push({ title: line.slice(0, -1), rows: [] });
			continue;
		}
		const m = line.trim().match(/^(.*?\S)(?:\s{2,}(.*))?$/);
		sections.at(-1).rows.push([m[1], m[2] || '']);
	}
	const body = sections
		.map(
			(s) =>
				`## ${s.title}\n\n| Command | What it does |\n|---|---|\n` +
				s.rows.map(([c, d]) => `| \`labmon ${c.replace(/\|/g, '\\|')}\` | ${cell(d)} |`).join('\n'),
		)
		.join('\n\n');
	const md = `---
title: Commands
description: Every labmon command on the hub, for people and agents.
editUrl: ${JSON.stringify(`${github}/edit/main/scripts/labmon.py`)}
---

<!-- Generated from labmon --help by scripts/sync-docs.mjs. -->

Run \`labmon\` on the hub, or over SSH (\`ssh hub labmon status\`). Every command
prints one JSON document and exits non-zero when it fails, so agents can use it
as well as people.

Two options apply to every command:

- \`--config FILE\`: the hub config (default \`$LABMON_CONFIG\` or
  \`~/.config/labmon/config.json\`).
- \`--author NAME\`: who is making the change, for example \`claude-code\`
  (default \`$LABMON_AUTHOR\` or \`cli\`). It is shown in the activity feed.

${body}

Agents that speak MCP get the same operations as tools; see
[Driving LabMon with an agent](/agents/agent-guide/). Node enrollment uses
separate scripts; see [Add nodes](/start/add-nodes/).
`;
	writeFileSync(join(out, 'reference/commands.md'), md);
}

for (const page of pages) convert(page);
widgets();
commands();
console.log(`sync-docs: wrote ${pages.length + 2} pages from ../docs and ../scripts`);
