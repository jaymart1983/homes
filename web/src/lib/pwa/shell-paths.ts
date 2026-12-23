// Path rule of the service worker (MOB-01).
// The server gives some pages and endpoints that are not app routes, for example the OAuth consent page.
// The service worker must not handle them and must not store them as the app shell.

/** Server paths. The rule refuses the path itself and each path below it. */
const SERVER_PATHS = ['/authorize', '/token', '/register', '/revoke', '/mcp', '/healthz'];
/** Server path groups. The rule refuses each path that starts with one of them. */
const SERVER_PREFIXES = ['/api/', '/auth/', '/tiles/', '/.well-known/'];

/** True when the path is a route of the web app. False for a server page or a server endpoint. */
export function isAppPath(pathname: string): boolean {
	if (SERVER_PREFIXES.some((p) => pathname.startsWith(p))) return false;
	return !SERVER_PATHS.some((p) => pathname === p || pathname.startsWith(p + '/'));
}
