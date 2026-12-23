// Theme: system, light or dark (PLAN.md section 12.4, Settings).
// The module sets data-theme on the html element. app.css reads it.
import { getThemePref, setThemePref, type ThemePref } from './prefs';

class Theme {
	pref = $state<ThemePref>('system');
	systemDark = $state(false);
	effective = $derived<'light' | 'dark'>(
		this.pref === 'system' ? (this.systemDark ? 'dark' : 'light') : this.pref
	);

	init(): void {
		this.pref = getThemePref();
		const mq = window.matchMedia('(prefers-color-scheme: dark)');
		this.systemDark = mq.matches;
		mq.addEventListener('change', (e) => (this.systemDark = e.matches));
		$effect.root(() => {
			$effect(() => {
				document.documentElement.dataset.theme = this.effective;
			});
		});
	}

	set(pref: ThemePref): void {
		this.pref = pref;
		setThemePref(pref);
	}
}

export const theme = new Theme();
