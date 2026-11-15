// Entry of the local error page www/offline.html. scripts/build-shell.mjs bundles it to www/offline.js.
import { OfflineController, fetchProbe, startAttempt } from './offline.ts';

const statusEl = document.getElementById('status');
const retryEl = document.getElementById('retry');

// The record of the last return to the app. It stays for this web view session only.
const BOUNCE_KEY = 'scout-offline-bounce';

function readBounce(): unknown {
	try {
		return JSON.parse(window.sessionStorage.getItem(BOUNCE_KEY) ?? 'null');
	} catch {
		return null;
	}
}

function writeBounce(attempt: number): void {
	try {
		window.sessionStorage.setItem(BOUNCE_KEY, JSON.stringify({ attempt, leftAt: Date.now() }));
	} catch {
		// The storage is not available. The back-off then starts at the first step on each load.
	}
}

const controller = new OfflineController(
	{
		probe: () => fetchProbe(window.fetch.bind(window)),
		leave: (url) => window.location.replace(url),
		schedule: (fn, ms) => window.setTimeout(fn, ms),
		cancel: (id) => window.clearTimeout(id),
		isVisible: () => document.visibilityState === 'visible',
		isOnline: () => navigator.onLine,
		status: (text) => {
			if (statusEl) statusEl.textContent = text;
		},
		onLeave: writeBounce
	},
	startAttempt(readBounce(), Date.now())
);

retryEl?.addEventListener('click', () => void controller.checkNow());
window.addEventListener('online', () => controller.onOnline());
document.addEventListener('visibilitychange', () => controller.onVisible());
controller.start();
