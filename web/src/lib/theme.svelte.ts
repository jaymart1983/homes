// Theme & movable chrome facade backed by @mwap/ui v0.15.0 themeStore.
// Preserves theme.effective ('light' | 'dark') for MapLibre basemap styling while delegating
// preset themes (Lumina, Obsidian Flow, Editorial Minimal, Warm Parchment, Classic Light/Dark),
// accents, canvas tint, and movable chrome layouts to themeStore.
import { getThemePref, setThemePref, type ThemePref } from './prefs';
import { THEME_PRESETS, themeStore } from '../../vendor/mwap-ui/src/lib/theme.svelte';

const DARK_PRESETS = new Set(THEME_PRESETS.filter((p) => p.mode === 'dark').map((p) => p.id));

class Theme {
	get pref(): ThemePref {
		return themeStore.scheme;
	}

	get effective(): 'light' | 'dark' {
		if (themeStore.theme) {
			return DARK_PRESETS.has(themeStore.theme) ? 'dark' : 'light';
		}
		if (themeStore.scheme === 'dark') return 'dark';
		if (themeStore.scheme === 'light') return 'light';
		return themeStore.systemResolved;
	}

	init(): () => void {
		// One-time migration from legacy scout.theme key when no platform theme/scheme is stored yet.
		try {
			if (!localStorage.getItem('mwap-theme') && !localStorage.getItem('color-scheme')) {
				const legacy = getThemePref();
				if (legacy === 'light' || legacy === 'dark') {
					localStorage.setItem('color-scheme', legacy);
				}
			}
		} catch {
			// Ignore blocked storage.
		}
		return themeStore.init();
	}

	set(pref: ThemePref): void {
		setThemePref(pref);
		themeStore.setScheme(pref);
	}
}

export const theme = new Theme();
export { themeStore };
