// In-app navigation from the shell script. The shell script runs outside the SvelteKit bundle.
//
// Contract with the web app (scout/web):
// - If the web app sets window.__scoutNavigate = (path) => goto(path), the shell calls it.
// - If not, the shell clicks a temporary link inside the SvelteKit root element. The SvelteKit router
//   handles the click as a client-side navigation. If the router is not ready, the browser loads the path.
import { safeAppPath } from './links.ts';

export interface NavigateHost {
	/** The hook of the web app, if it exists. */
	hook(): ((path: string) => unknown) | undefined;
	/** Click a temporary link to the path. */
	clickLink(path: string): void;
	/** Load the path with a full page load. */
	assign(path: string): void;
	/** The current path, query and fragment. */
	current(): string;
}

export type NavigateResult = 'hook' | 'link' | 'assign' | 'same' | 'refused';

export function navigateInApp(host: NavigateHost, input: unknown): NavigateResult {
	const path = safeAppPath(input);
	if (!path) return 'refused';
	if (host.current() === path) return 'same';
	const hook = host.hook();
	if (typeof hook === 'function') {
		try {
			hook(path);
			return 'hook';
		} catch {
			// The hook failed. Use the next method.
		}
	}
	try {
		host.clickLink(path);
		return 'link';
	} catch {
		host.assign(path);
		return 'assign';
	}
}

/** The NavigateHost for a real browser window. */
export function browserNavigateHost(win: Window & { __scoutNavigate?: unknown }): NavigateHost {
	const doc = win.document;
	return {
		hook: () => (typeof win.__scoutNavigate === 'function' ? (win.__scoutNavigate as (p: string) => unknown) : undefined),
		clickLink: (path) => {
			// app.html puts the SvelteKit root in the first element of body. The router listens there.
			const root = doc.body.firstElementChild ?? doc.body;
			const a = doc.createElement('a');
			a.href = path;
			a.style.display = 'none';
			root.appendChild(a);
			try {
				a.click();
			} finally {
				a.remove();
			}
		},
		assign: (path) => win.location.assign(path),
		current: () => win.location.pathname + win.location.search + win.location.hash
	};
}
