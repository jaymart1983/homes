// Entry of the local error page www/offline.html. scripts/build-shell.mjs bundles it to www/offline.js.
import { OfflineController, fetchProbe } from './offline.ts';

const statusEl = document.getElementById('status');
const retryEl = document.getElementById('retry');

const controller = new OfflineController({
	probe: () => fetchProbe(window.fetch.bind(window)),
	leave: (url) => window.location.replace(url),
	schedule: (fn, ms) => window.setTimeout(fn, ms),
	cancel: (id) => window.clearTimeout(id),
	isVisible: () => document.visibilityState === 'visible',
	isOnline: () => navigator.onLine,
	status: (text) => {
		if (statusEl) statusEl.textContent = text;
	}
});

retryEl?.addEventListener('click', () => void controller.checkNow());
window.addEventListener('online', () => controller.onOnline());
document.addEventListener('visibilitychange', () => controller.onVisible());
controller.start();
