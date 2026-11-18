// "Drive with me" on the map (MOB-01). The Profile popup turns it on and off (owner, 2026-11-18).
// The map page shows the Drive overlay while it is on.
let on = $state(false);

export const driveMode = {
	get on(): boolean {
		return on;
	},
	set on(value: boolean) {
		on = value;
	}
};
