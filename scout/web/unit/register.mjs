// Module resolve hook for the web unit tests. Use: node --import ./unit/register.mjs --test 'unit/**/*.test.ts'
// Node runs the TypeScript files with type stripping.
// The app source uses relative imports with no extension, as Vite permits.
// This hook adds ".ts" to such an import when Node cannot find the file.
import { registerHooks } from 'node:module';

registerHooks({
	resolve(specifier, context, nextResolve) {
		try {
			return nextResolve(specifier, context);
		} catch (err) {
			const relative = specifier.startsWith('./') || specifier.startsWith('../');
			const noExtension = !/\.[cm]?[jt]s$/.test(specifier);
			if (relative && noExtension && err && err.code === 'ERR_MODULE_NOT_FOUND') {
				return nextResolve(`${specifier}.ts`, context);
			}
			throw err;
		}
	}
});
