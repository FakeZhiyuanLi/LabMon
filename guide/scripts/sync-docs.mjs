// Copies the repo's own docs into the guide, so they have one source.
//
//   ../docs/agent-guide.md  -> src/content/docs/agents/agent-guide.md
//   ../docs/providers.md    -> src/content/docs/agents/providers.md
//   ../docs/agent-hooks.md  -> src/content/docs/agents/hooks.md
//   ../docs/operations.md   -> src/content/docs/operations/running.md
//   ../docs/notifications.md -> src/content/docs/operations/notifications.md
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
	{ from: 'docs/agent-hooks.md', to: 'agents/hooks.md' },
	{ from: 'docs/operations.md', to: 'operations/running.md' },
	{ from: 'docs/notifications.md', to: 'operations/notifications.md' },
];

// Where a link to another repo file goes in the guide.
const routes = {
	'agent-guide.md': '/agents/agent-guide/',
	'providers.md': '/agents/providers/',
	'agent-hooks.md': '/agents/hooks/',
	'operations.md': '/operations/running/',
	'notifications.md': '/operations/notifications/',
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
	const text = callouts(
		body
			.split('\n')
			.map((line) => {
				if (/^\s*```/.test(line)) fenced = !fenced;
				return fenced ? line : line.replace(/\]\(([^)\s]+)\)/g, (_, t) => `](${rewriteLink(t)})`);
			})
			.join('\n'),
	);
	const front = [
		'---',
		`title: ${JSON.stringify(title)}`,
		`description: ${JSON.stringify(describe(body))}`,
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

// The page description: the first paragraph of the source, as plain text.
function describe(body) {
	const para = body
		.split(/\n\s*\n/)
		.find((p) => p.trim() && !/^\s*(#|```|\||>|-|\d+\.)/.test(p));
	if (!para) return '';
	const plain = para
		.replace(/\s+/g, ' ')
		.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
		.replace(/[`*_]/g, '')
		.trim();
	if (plain.length <= 160) return plain;
	const cut = plain.slice(0, 157);
	return `${cut.slice(0, cut.lastIndexOf(' '))}…`;
}

// GitHub alerts in the sources (> [!NOTE], > [!CAUTION] ...) become
// Starlight asides, so they look like callouts on both sites.
function callouts(text) {
	const kinds = { NOTE: 'note', TIP: 'tip', IMPORTANT: 'note', WARNING: 'caution', CAUTION: 'caution' };
	const lines = text.split('\n');
	const result = [];
	for (let i = 0; i < lines.length; i++) {
		const start = lines[i].match(/^> \[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$/);
		if (!start) {
			result.push(lines[i]);
			continue;
		}
		result.push(`:::${kinds[start[1]]}`);
		while (i + 1 < lines.length && /^>( |$)/.test(lines[i + 1])) result.push(lines[++i].replace(/^> ?/, ''));
		result.push(':::');
	}
	return result.join('\n');
}

function widgets() {
	const py = `
import json, sys
sys.path.insert(0, sys.argv[1])
import dashboard_spec as s
print(json.dumps({"catalog": s.CATALOG, "common": s.COMMON_OPTIONS, "pages": s.BUILTIN_PAGES,
                  "metrics": s.METRICS, "ranges": s.RANGES, "default_nav": s.DEFAULT_SPEC["nav"],
                  "limits": {"pages": s.MAX_PAGES, "widgets": s.MAX_WIDGETS, "list": s.MAX_LIST, "links": s.MAX_LINKS,
                             "checks": s.MAX_CHECKS_PER_WIDGET, "layout_checks": s.MAX_CHECKS_PER_LAYOUT}}))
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
	const sectionsW = Object.entries(spec.catalog).map(([type, w]) => {
		const opts = Object.entries(w.options).map(([n, o]) => `- ${optionText(n, o)}`);
		return `### \`${type}\`\n\n${cell(w.description)}.\n\n${opts.length ? `Options:\n\n${opts.join('\n')}` : 'No options of its own.'}`;
	});
	const md = `---
title: Widgets and pages
description: Every widget, built-in page and metric that a dashboard layout can use.
editUrl: ${JSON.stringify(`${github}/edit/main/scripts/dashboard_spec.py`)}
---

<!-- Generated from scripts/dashboard_spec.py by scripts/sync-docs.mjs. -->

A dashboard layout is a list of pages, each with a list of widgets. It is
stored as JSON, called the *spec*. This page lists everything a layout can use. It is built from the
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

${sectionsW.join('\n\n')}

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
${spec.limits.links} links. An \`http-check\` widget holds at most ${spec.limits.checks} checks, and a
layout at most ${spec.limits.layout_checks} distinct check URLs across all its widgets (the same URL
in two widgets counts once). A layout over any limit is rejected with an error that names it.

See [Edit the layout](/dashboard/layout/) for how a layout is changed, and
[Work with your agent](/agents/agent-guide/#a-whole-layout-in-one-example)
for a whole layout.
`;
	writeFileSync(join(out, 'reference/widgets.md'), md);
}

function commands() {
	const help = execFileSync('python3', [join(repo, 'scripts/labmon.py'), '--help'], { encoding: 'utf8' });
	// A description too long for its line continues on the next one, indented far in.
	const lines = help.replace(/\n {20,}(?=\S)/g, '    ').split('\n');
	// A section title is an unindented line ending in ":" with an indented line after it.
	const isTitle = (l, i) => /^\S.*:$/.test(l) && /^\s{2}\S/.test(lines[i + 1] || '');
	const start = lines.findIndex((l, i) => isTitle(l, i) && !l.startsWith('usage'));
	const end = lines.findIndex((l, i) => i > start && /^(positional arguments|options|optional arguments):/.test(l));
	if (start < 0 || end < 0) throw new Error('labmon --help changed shape; update commands() in sync-docs.mjs');
	const cell = (s) => s.replace(/\|/g, '\\|').replace(/</g, '&lt;');
	const sections = [];
	for (const [i, line] of lines.slice(start, end).entries()) {
		if (!line.trim()) continue;
		if (isTitle(line, start + i)) {
			sections.push({ title: line.slice(0, -1).replace(/\s*\(.*\)$/, ''), note: (line.match(/\((.*)\):$/) || [])[1], rows: [] });
			continue;
		}
		const m = line.trim().match(/^(.*?\S)(?:\s{2,}(.*))?$/);
		if (!m[2]) throw new Error(`labmon --help: "${m[1]}" has no description; give each command its own line`);
		sections.at(-1).rows.push([m[1], m[2][0].toUpperCase() + m[2].slice(1)]);
	}
	const body = sections
		.map(
			(s) =>
				`## ${s.title}\n\n${s.note ? `${s.note[0].toUpperCase()}${s.note.slice(1)}.\n\n` : ''}| Command | What it does |\n|---|---|\n` +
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

## Node scripts

Adding and removing nodes uses three scripts. Run the first two on the hub,
in your LabMon folder (\`cd ~/LabMon\`), and the third on the node, in the
bundle folder. See [Add nodes](/start/add-nodes/) for the whole procedure.

| Command | What it does |
|---|---|
| \`python3 scripts/node_enroll.py bundle ID --role TEXT\` | Build a one-time bundle for a new node. \`--role\` is a short description for the node card. \`--ssh-target user@host\` sets the SSH login. |
| \`python3 scripts/node_enroll.py deliver ID\` | Copy the bundle to the node over your SSH access and unpack it |
| \`python3 scripts/node_enroll.py enroll ID --check\` | Verify the node and print the summary, without registering it |
| \`python3 scripts/node_enroll.py enroll ID\` | Verify the node and add it to the registry after you type its id |
| \`python3 scripts/node_enroll.py ssh-add ID --target user@host --role TEXT\` | Add a node without Tailscale, read over SSH |
| \`python3 scripts/node_enroll.py ssh-remove --target user@host\` | Take the hub's key and readers off an SSH node |
| \`python3 scripts/node_registry.py validate\` | Check the registry file |
| \`python3 scripts/node_registry.py check-tailscale\` | Compare the registry with the live tailnet |
| \`python3 scripts/node_registry.py retire ID --apply\` | Stop monitoring a node and keep its record |
| \`python3 prepare_node.py check\` | On the node: check that it can be enrolled. Changes nothing. |
| \`python3 prepare_node.py all\` | On the node: install Glances and the readers, and write the evidence for \`enroll\` |
| \`python3 prepare_node.py remove-key\` | On the node: remove the key line that enrollment added (never your own login key) |

Agents that speak MCP get the same operations as tools; see
[Work with your agent](/agents/agent-guide/).
`;
	writeFileSync(join(out, 'reference/commands.md'), md);
}

for (const page of pages) convert(page);
widgets();
commands();
console.log(`sync-docs: wrote ${pages.length + 2} pages from ../docs and ../scripts`);
