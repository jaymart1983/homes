// The Files store (AIR-PLAN 3.2 and 3.4). Stub of PR-0. Owner: stream S4 (Files).
// openId is the File that shows over the drawer. null: no File is open.

let openId = $state<number | null>(null);
let version = $state(0);

export const filesStore = {
	get openId(): number | null {
		return openId;
	},
	/** A counter that grows on each refresh() call. The drawer reloads its tiles when it changes. */
	get version(): number {
		return version;
	},
	open(id: number): void {
		openId = id;
	},
	close(): void {
		openId = null;
	},
	refresh(): void {
		version += 1;
	}
};
