// "Install app" (owner, 2026-11-19): the owner and his wife install the web app on the phone in place of the
// phone shells. The installed app keeps the session (sessions slide to 90 days) and can receive Web Push.
//
// - Android and desktop Chrome: the browser sends "beforeinstallprompt". The store keeps the event.
//   A tap on "Install" calls prompt(). The browser allows prompt() only one time for each event.
// - iPhone Safari: the browser has no install event. The app shows the hint "Tap Share, then Add to Home Screen".
// - The app from the Home Screen (display-mode standalone or navigator.standalone) shows no install item.
// - The phone shells (window.scoutShell) are apps already. They show no install item.
// - A dismissal of the install banner stays on this device (localStorage).
import { isStandalone, shellApi } from '../push/push';

/** The event of Chrome. TypeScript has no type for it. */
interface InstallPromptEvent extends Event {
	prompt(): Promise<void>;
	userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>;
}

export type InstallKind = 'prompt' | 'ios' | 'none';

const DISMISS_KEY = 'scout.install.dismissed';

export function isIosBrowser(): boolean {
	const ua = navigator.userAgent;
	return /iPhone|iPad|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
}

function readFlag(key: string): boolean {
	try {
		return localStorage.getItem(key) !== null;
	} catch {
		return false;
	}
}

class Install {
	/** The kept install event, or null. */
	private event = $state<InstallPromptEvent | null>(null);
	standalone = $state(false);
	installed = $state(false);
	dismissed = $state(false);

	/** How this device can install the app now. */
	kind = $derived.by<InstallKind>(() => {
		if (this.standalone || this.installed) return 'none';
		if (this.event) return 'prompt';
		return this.ios ? 'ios' : 'none';
	});

	private ios = false;
	private started = false;

	/** Start to listen. Call it as early as possible, because Chrome sends the event soon after the load. */
	start(): void {
		if (this.started || typeof window === 'undefined') return;
		this.started = true;
		if (shellApi()) {
			this.installed = true;
			return;
		}
		this.standalone = isStandalone();
		this.ios = isIosBrowser();
		this.dismissed = readFlag(DISMISS_KEY);
		window.addEventListener('beforeinstallprompt', (e) => {
			// Stop the mini bar of Chrome. The app shows its own banner and menu item.
			e.preventDefault();
			this.event = e as InstallPromptEvent;
		});
		window.addEventListener('appinstalled', () => {
			this.installed = true;
			this.event = null;
		});
		window.matchMedia?.('(display-mode: standalone)').addEventListener?.('change', (e) => (this.standalone = e.matches));
	}

	/** Show the install dialog of the browser. Call this from a tap only. Return true when the user accepted. */
	async prompt(): Promise<boolean> {
		const e = this.event;
		if (!e) return false;
		// The browser allows prompt() only one time for each event.
		this.event = null;
		await e.prompt();
		const choice = await e.userChoice;
		if (choice.outcome === 'accepted') this.installed = true;
		return choice.outcome === 'accepted';
	}

	/** Hide the install banner on this device. The menu item stays. */
	dismiss(): void {
		this.dismissed = true;
		try {
			localStorage.setItem(DISMISS_KEY, String(Date.now()));
		} catch {
			// Storage can be off. The banner then shows again at the next start.
		}
	}
}

export const install = new Install();
install.start();
