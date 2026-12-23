// The settings of the page frame (AIR-PLAN S2). A page can set a title and an OK action.
// The root layout clears both on each navigation.

type OkAction = () => void | Promise<void>;

let title = $state<string | null>(null);
let onok = $state<OkAction | null>(null);

export const pageFrame = {
	/** A title that replaces the default title of the route. */
	get title(): string | null {
		return title;
	},
	set title(value: string | null) {
		title = value;
	},
	/** The OK button runs this action first. The frame goes to the map only when the action does not throw. */
	get onok(): OkAction | null {
		return onok;
	},
	set onok(value: OkAction | null) {
		onok = value;
	},
	reset(): void {
		title = null;
		onok = null;
	}
};
