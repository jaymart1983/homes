// Move the SvelteKit boot script out of build/index.html into a separate file.
//
// The E-7 policy has "script-src 'self'". The browser blocks each inline script under that policy.
// SvelteKit writes one inline boot script into the fallback page. This step moves that script to
// /_app/boot.<hash>.js and loads it with a classic script tag, so document.currentScript still works.
// The step fails when the page has no inline script or more than one. Then the build stops.
import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const buildDir = fileURLToPath(new URL('../build/', import.meta.url));
const pagePath = buildDir + 'index.html';
const html = readFileSync(pagePath, 'utf8');

const inline = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)];
if (inline.length !== 1) {
	console.error(`externalize-boot: expected 1 inline script in build/index.html, found ${inline.length}.`);
	process.exit(1);
}
const body = inline[0][1].trim() + '\n';
const hash = createHash('sha256').update(body).digest('hex').slice(0, 12);
const name = `_app/boot.${hash}.js`;
writeFileSync(buildDir + name, body);
writeFileSync(pagePath, html.replace(inline[0][0], `<script src="/${name}"></script>`));

if (/<script>/.test(readFileSync(pagePath, 'utf8'))) {
	console.error('externalize-boot: build/index.html still has an inline script.');
	process.exit(1);
}
console.log(`externalize-boot: moved the boot script to /${name}.`);
