// The unread notification count (AIR-PLAN 3.2 and 3.4). Stub of PR-0. Owner: stream S4 (Files).
// S4 loads it from GET /api/notifications. The stub stays at 0 and sends no request.

let unread = $state(0);

export const notify = {
	get unread(): number {
		return unread;
	},
	async load(): Promise<void> {
		unread = 0;
	}
};
