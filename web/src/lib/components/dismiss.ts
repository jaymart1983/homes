/**
 * Close a pop-up on a press outside it or on Escape (owner, 2026-11-17).
 * Use it on the root element of each map pop-up: `use:dismiss={{ onclose, ignore: '[data-testid="pill-bar"]' }}`.
 * The action listens to pointerdown in the capture phase, so a map pan or a tap on a map pin also closes the pop-up.
 */

export interface DismissOptions {
	onclose: () => void;
	/** A CSS selector. A press inside a matching element does not close the pop-up. Use it for the toggle button. */
	ignore?: string;
	/** False stops the action, for example while the user draws on the map. */
	enabled?: boolean;
}

/** The minimum of an element that the outside test needs. */
interface Box {
	contains(other: unknown): boolean;
}

/** The minimum of an event target that the outside test needs. */
interface Target {
	closest?: (selector: string) => unknown;
}

/**
 * True when a press on `target` is outside the pop-up `node`.
 * A press inside an open dialog is not outside, because a dialog of the pop-up shows in the top layer.
 */
export function isOutside(node: Box, target: unknown, ignore?: string): boolean {
	if (!target || node.contains(target)) return false;
	const t = target as Target;
	if (typeof t.closest !== 'function') return true;
	if (t.closest('dialog[open]')) return false;
	if (ignore && t.closest(ignore)) return false;
	return true;
}

export function dismiss(node: HTMLElement, options: DismissOptions) {
	let opts = options;

	function onpointer(e: PointerEvent) {
		if (opts.enabled === false) return;
		if (isOutside(node, e.target, opts.ignore)) opts.onclose();
	}

	function onkey(e: KeyboardEvent) {
		if (opts.enabled === false || e.key !== 'Escape' || e.defaultPrevented) return;
		// Escape in an open dialog closes the dialog only.
		const t = e.target as Target | null;
		if (t && typeof t.closest === 'function' && t.closest('dialog[open]')) return;
		opts.onclose();
	}

	document.addEventListener('pointerdown', onpointer, true);
	window.addEventListener('keydown', onkey);
	return {
		update(next: DismissOptions) {
			opts = next;
		},
		destroy() {
			document.removeEventListener('pointerdown', onpointer, true);
			window.removeEventListener('keydown', onkey);
		}
	};
}
