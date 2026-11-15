// Bundle the shell scripts into www/ with esbuild.
// - www/scout-shell.js: the script that the native shell adds to each app page (src/shell.ts).
// - www/offline.js: the script of the local error page www/offline.html (src/offline-page.ts).
// Capacitor copies www/ into the native projects (npx cap sync). The output is classic script code (IIFE),
// because a WKUserScript cannot be an ES module.
import { build } from 'esbuild';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');

const common = {
	bundle: true,
	format: 'iife',
	platform: 'browser',
	// iOS 15 is the lowest version that Capacitor 8 supports.
	target: ['safari15', 'chrome100'],
	legalComments: 'none',
	minify: false,
	sourcemap: false,
	logLevel: 'warning'
};

await build({
	...common,
	entryPoints: [join(root, 'src/shell.ts')],
	outfile: join(root, 'www/scout-shell.js'),
	banner: { js: '// Scout Guide shell script. Generated from scout/mobile/src/shell.ts. Do not edit.' }
});
await build({
	...common,
	entryPoints: [join(root, 'src/offline-page.ts')],
	outfile: join(root, 'www/offline.js'),
	banner: { js: '// Scout Guide offline page script. Generated from scout/mobile/src/offline-page.ts. Do not edit.' }
});
console.log('[mobile] Built www/scout-shell.js and www/offline.js.');
