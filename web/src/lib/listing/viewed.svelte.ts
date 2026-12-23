// Listings that this browser opened before. The map draws them pink (the Zillow look).
// The server has no field for this. The ids stay in localStorage of this browser.
const KEY = 'scout.viewedListings';
const MAX = 3000;

function read(): number[] {
	try {
		const raw = JSON.parse(localStorage.getItem(KEY) ?? '[]') as unknown;
		return Array.isArray(raw) ? raw.filter((v): v is number => Number.isInteger(v) && v > 0) : [];
	} catch {
		return [];
	}
}

class ViewedListings {
	list = $state<number[]>([]);
	ids = $derived(new Set(this.list));
	private loaded = false;

	load(): void {
		if (this.loaded || typeof localStorage === 'undefined') return;
		this.loaded = true;
		this.list = read();
	}

	add(id: number): void {
		this.load();
		if (!Number.isInteger(id) || id <= 0 || this.ids.has(id)) return;
		this.list = [...this.list, id].slice(-MAX);
		try {
			localStorage.setItem(KEY, JSON.stringify(this.list));
		} catch {
			// Storage can be off. The mark stays for this page only.
		}
	}
}

export const viewedListings = new ViewedListings();
