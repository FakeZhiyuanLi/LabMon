// After `astro build`: give every page a Content-Security-Policy <meta> that
// allows only this page's own inline scripts (by SHA-256) and scripts from
// this site. The web server's header adds the rest of the policy; a browser
// enforces both, so inline scripts that are not hashed here never run.
import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const dist = new URL('../dist/', import.meta.url).pathname;

function* htmlFiles(dir) {
	for (const name of readdirSync(dir)) {
		const path = join(dir, name);
		if (statSync(path).isDirectory()) yield* htmlFiles(path);
		else if (name.endsWith('.html')) yield path;
	}
}

let pages = 0;
for (const file of htmlFiles(dist)) {
	const html = readFileSync(file, 'utf8');
	if (html.includes('http-equiv="content-security-policy"')) throw new Error(`${file} already has a CSP meta tag`);
	const hashes = new Set();
	for (const [, attrs, body] of html.matchAll(/<script([^>]*)>([\s\S]*?)<\/script>/g)) {
		if (/\bsrc=/.test(attrs)) continue;
		hashes.add(`'sha256-${createHash('sha256').update(body, 'utf8').digest('base64')}'`);
	}
	const policy = ["script-src 'self' 'wasm-unsafe-eval'", ...hashes].join(' ');
	const meta = `<meta http-equiv="content-security-policy" content="${policy}">`;
	const at = html.search(/<meta charset="utf-8"\s*\/?>/i);
	if (at < 0) throw new Error(`${file} has no <meta charset> to put the CSP after`);
	const end = html.indexOf('>', at) + 1;
	writeFileSync(file, html.slice(0, end) + meta + html.slice(end));
	pages++;
}
console.log(`csp-meta: added a script policy to ${pages} pages`);
