// Live mail events (M8a, design subsystem-mail.md section 9.6).
//
// The mail screen opens one event stream at /api/mail/events. The server sends one event "mail" when the
// mailbox of the person changed. The event holds no mail data. The screen then loads its data again.
// The screen runs no timer that asks the server for new mail.
//
// Rules:
// - The browser opens the stream again after a normal end (the server ends each stream after 30 minutes).
// - An answer that is not a stream (for example 401 after a sign-out) closes the stream. The next try
//   comes after RETRY_MS, and only while the page is visible.
// - Each new connection after the first one gives one call of the listener. A change that occurred while
//   the stream was down is thus loaded. The first connection gives no call, because the screen loads its
//   data when it starts.
// - Many events in a short time give one call of the listener.

const URL_PATH = '/api/mail/events';
const DEBOUNCE_MS = 400;
const RETRY_MS = 60_000;

/** Open the stream. Call onChange after each change. Return a function that closes the stream. */
export function watchMail(onChange: () => void): () => void {
	if (typeof EventSource === 'undefined') return () => {};
	let source: EventSource | null = null;
	let debounce: ReturnType<typeof setTimeout> | null = null;
	let retry: ReturnType<typeof setTimeout> | null = null;
	let closed = false;
	let wasOpen = false;

	function fire() {
		if (debounce) return;
		debounce = setTimeout(() => {
			debounce = null;
			if (!closed) onChange();
		}, DEBOUNCE_MS);
	}

	function open() {
		if (closed || source) return;
		const next = new EventSource(URL_PATH);
		source = next;
		next.addEventListener('mail', fire);
		next.addEventListener('open', () => {
			// The stream was down before this point. An event can be lost in that time. Load one time.
			if (wasOpen) fire();
			wasOpen = true;
		});
		next.addEventListener('error', () => {
			// CONNECTING means that the browser opens the stream again. CLOSED means that it gave up.
			if (next.readyState !== EventSource.CLOSED) return;
			next.close();
			if (source === next) source = null;
			if (!closed && !retry) {
				retry = setTimeout(() => {
					retry = null;
					if (document.visibilityState === 'visible') open();
				}, RETRY_MS);
			}
		});
	}

	function onVisible() {
		if (document.visibilityState === 'visible' && !source && !retry) open();
	}

	document.addEventListener('visibilitychange', onVisible);
	open();
	return () => {
		closed = true;
		document.removeEventListener('visibilitychange', onVisible);
		if (debounce) clearTimeout(debounce);
		if (retry) clearTimeout(retry);
		source?.close();
		source = null;
	};
}

/** Show the count of unread Inbox threads on the app icon, when the browser can do it. */
export function setMailBadge(count: number | null | undefined): void {
	const nav = navigator as Navigator & { setAppBadge?: (n?: number) => Promise<void>; clearAppBadge?: () => Promise<void> };
	if (typeof count !== 'number' || !Number.isFinite(count)) return;
	try {
		// M8b: in the iPhone app and the Android app, the phone shell sets the badge.
		const shell = (window as Window & { scoutShell?: { setBadge?: (n: number) => Promise<boolean> } }).scoutShell;
		if (typeof shell?.setBadge === 'function') void shell.setBadge(Math.max(0, Math.trunc(count))).catch(() => {});
		if (count > 0) void nav.setAppBadge?.(count)?.catch(() => {});
		else void nav.clearAppBadge?.()?.catch(() => {});
	} catch {
		// The badge is optional.
	}
}
