// Preferences of this browser. Browser storage can fail (private mode, blocked storage).
// Each read and write is in try/catch, and each value has a default.

export type ThemePref = 'system' | 'light' | 'dark';
export type BasemapPref = 'auto' | 'local';

const KEYS = { theme: 'scout.theme', basemap: 'scout.basemap', layers: 'scout.layers' } as const;

function read(key: string): string | null {
	try {
		return localStorage.getItem(key);
	} catch {
		return null;
	}
}

function write(key: string, value: string): void {
	try {
		localStorage.setItem(key, value);
	} catch {
		// The preference applies to this page view only.
	}
}

export function getThemePref(): ThemePref {
	const v = read(KEYS.theme);
	return v === 'light' || v === 'dark' ? v : 'system';
}

export function setThemePref(v: ThemePref): void {
	write(KEYS.theme, v);
}

export function getBasemapPref(): BasemapPref {
	return read(KEYS.basemap) === 'local' ? 'local' : 'auto';
}

export function setBasemapPref(v: BasemapPref): void {
	write(KEYS.basemap, v);
}

export function getLayerPrefs(): Record<string, boolean> {
	try {
		const v = JSON.parse(read(KEYS.layers) ?? '{}');
		return v && typeof v === 'object' ? v : {};
	} catch {
		return {};
	}
}

export function setLayerPrefs(v: Record<string, boolean>): void {
	write(KEYS.layers, JSON.stringify(v));
}
