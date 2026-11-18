// The Files store (AIR-PLAN 3.2 and 3.4). Owner: stream S4 (Files).
// openId is the File that shows over the drawer. null: no File is open.
// drawerOpen: the Files drawer at the right edge of the map is out.
// A deep link /?file=<id> opens the File (fromLocation).

let openId = $state<number | null>(null);
let version = $state(0);
let drawerOpen = $state(false);
let aifId = $state<number | null>(null);
let expanded = $state(false);
/** The File page (/file/<id>) opens a File in its own tab by a URL change. null: the map drawer. */
let opener: ((id: number) => void) | null = null;

/** Return the File id of a ?file=<id> query, or null. */
export function fileIdFromSearch(search: string): number | null {
	const match = /[?&]file=([1-9][0-9]{0,15})(?:[&#]|$)/.exec(search);
	return match ? Number(match[1]) : null;
}

export const filesStore = {
	get openId(): number | null {
		return openId;
	},
	/** A counter that grows on each refresh() call. The drawer reloads its tiles when it changes. */
	get version(): number {
		return version;
	},
	get drawerOpen(): boolean {
		return drawerOpen;
	},
	set drawerOpen(value: boolean) {
		drawerOpen = value;
	},
	/** The File that opens with its AiF thread out (a handoff from AiR). null: none. */
	get aifId(): number | null {
		return aifId;
	},
	/** Round 4: the open File is the large view over the map (AiF, the File and the tiles side by side). */
	get expanded(): boolean {
		return expanded;
	},
	set expanded(value: boolean) {
		expanded = value;
	},
	/** The File page sets its own opener. null gives the map drawer back. */
	setOpener(fn: ((id: number) => void) | null): void {
		opener = fn;
	},
	/** Open a File. aif: also open its AiF thread. */
	open(id: number, aif = false): void {
		if (opener) {
			opener(id);
			return;
		}
		drawerOpen = true;
		openId = id;
		aifId = aif ? id : null;
	},
	close(): void {
		openId = null;
		expanded = false;
	},
	/** Fold the drawer to its tab. An open File stays open and shows again with the drawer. */
	minimize(): void {
		drawerOpen = false;
	},
	refresh(): void {
		version += 1;
	},
	/** Open the File of a ?file=<id> query. */
	fromLocation(search: string = location.search): void {
		const id = fileIdFromSearch(search);
		if (id !== null) this.open(id);
	}
};
