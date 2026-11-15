// Capacitor configuration for the Scout Guide phone shells (PLAN.md section 10 item 3, MOB-02 and MOB-03).
//
// Capacitor version decision (MOB-02, 2026-11-14): Capacitor 8.6.0.
// - Capacitor 9 has only a release candidate (9.0.0-rc.0, 2026-11-12). PLAN.md permits 9 only as a stable
//   release that is 14 days old or more.
// - 8.6.0 (2026-10-28) is the newest stable 8.x release that is 14 days old or more on 2026-11-14.
//   8.6.1 and 8.6.2 (2026-11-12) are too new.
//
// Shell mode (SCOUT_SHELL_MODE):
// - "remote" (default): the shell loads https://app.scoutguide.net (server.url). Without a network the shell
//   shows the local error page www/offline.html (server.errorPath). Capacitor documents server.url as
//   "not intended for use in production". The owner accepted this for a private app (PLAN.md section 10).
// - "bundled": the fallback of PLAN.md section 10 item 3. The shell contains the SPA build from ../web/build.
//   This mode is not tested. It needs more web changes. See scout/mobile/README.md.
import type { CapacitorConfig } from '@capacitor/cli';

export const APP_ID = 'net.scoutguide.app';
export const APP_NAME = 'Scout Guide';
export const APP_ORIGIN = 'https://app.scoutguide.net';
/** The web app reads this text in navigator.userAgent to find the phone shell. */
export const USER_AGENT_MARK = 'ScoutShell/1';

export type ShellMode = 'remote' | 'bundled';

export function shellMode(value: string | undefined): ShellMode {
	if (value === undefined || value === '' || value === 'remote') return 'remote';
	if (value === 'bundled') return 'bundled';
	throw new Error(`SCOUT_SHELL_MODE must be "remote" or "bundled". The value "${value}" is not valid.`);
}

export function buildConfig(mode: ShellMode): CapacitorConfig {
	const config: CapacitorConfig = {
		appId: APP_ID,
		appName: APP_NAME,
		webDir: 'www',
		appendUserAgent: USER_AGENT_MARK,
		loggingBehavior: 'debug',
		ios: {
			// The web app sets the safe areas with viewport-fit=cover and CSS env() values.
			contentInset: 'never',
			// The web view must not limit navigation to app-bound domains. The mail iframe uses a second origin.
			limitsNavigationsToAppBoundDomains: false,
			allowsLinkPreview: false
		},
		plugins: {
			PushNotifications: {
				// Show the alert, the badge and the sound also when the app is in the foreground.
				presentationOptions: ['badge', 'sound', 'alert']
			}
		}
	};
	if (mode === 'remote') {
		config.server = {
			url: APP_ORIGIN,
			errorPath: 'offline.html',
			cleartext: false
		};
	} else {
		// Fallback: the SPA files are in the app. The web app must then call the API at APP_ORIGIN.
		config.webDir = '../web/build';
		config.plugins = {
			...config.plugins,
			CapacitorHttp: { enabled: true },
			CapacitorCookies: { enabled: true }
		};
	}
	return config;
}

const config: CapacitorConfig = buildConfig(shellMode(process.env.SCOUT_SHELL_MODE));

export default config;
