// Position of the small listing preview card next to the pointer (./PeekCard.svelte, owner 2026-11-18).
// The File tile addresses and the map listing pins use the same card. The function has no page state.

/** The width of the card in px. */
export const PEEK_W = 210;
/** The room between the pointer and the card in px. */
export const PEEK_GAP = 14;
/** The minimum room between the card and the window edge in px. */
const EDGE = 8;

/**
 * Return the window position of the card. x is the pointer, mid is the vertical middle of the target (window px).
 * The card shows right of the pointer, or left of it at the right edge of the window. It stays inside the window.
 */
export function peekPosition(x: number, mid: number, cardH: number, winW: number, winH: number, cardW = PEEK_W): { left: number; top: number } {
	const left = x + PEEK_GAP + cardW <= winW - EDGE ? x + PEEK_GAP : Math.max(EDGE, x - PEEK_GAP - cardW);
	const top = Math.round(Math.min(winH - cardH - EDGE, Math.max(EDGE, mid - cardH / 2)));
	return { left, top };
}
