// One app-wide tooltip (owner, 2026-11-18): a small styled label for each control that shows only a symbol.
// The native title tooltip is slow (about 1 s) and often does not show on Safari.
// - Targets: an element with data-tip, or a button, link or toggle whose visible text has no word (for example
//   "⋮", "!", "✓", "×", an emoji or an icon). The text is data-tip, else the aria-label, else the title.
// - Timing: 200 ms after the pointer enters, at once on keyboard focus. Leave, blur, Escape and scroll hide it.
//   A long press (500 ms) shows it on a touch screen.
// - Place: above the control, below it when there is no room. Inside an open <dialog> (the top layer) the label
//   goes into the dialog, so it shows above the dialog.
// - The native title waits in data-tip-title while the label shows, so no second tooltip shows. aria-label stays.
// The root layout calls installTooltips() one time.

const SELECTOR = '[data-tip], button, a[href], [role="button"], [role="radio"], [role="switch"], [role="tab"], [role="menuitem"]';
const HOVER_MS = 200;
const PRESS_MS = 500;
const GAP = 8;

/** True when the visible text of a control has no word: a symbol, an emoji or an icon only. */
export function symbolOnly(text: string): boolean {
	return !/[\p{L}\p{N}]{2,}/u.test(text);
}

/** The tooltip text of a control, or null when it gets no tooltip. */
export function tipText(el: Element): string | null {
	const own = el.getAttribute('data-tip');
	if (own !== null) return own.trim() || null;
	if (!symbolOnly(el.textContent ?? '')) return null;
	const name = el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('data-tip-title');
	return name?.trim() || null;
}

/**
 * The place of a label of size w x h for a control rectangle r in a window of width vw and height vh:
 * above the control and centered, below it when the top has no room, always inside the window.
 */
export function placeTip(
	r: { left: number; top: number; width: number; height: number },
	w: number,
	h: number,
	vw: number,
	vh: number
): { left: number; top: number; below: boolean } {
	let top = r.top - h - GAP;
	let below = false;
	if (top < 4) {
		top = r.top + r.height + GAP;
		below = true;
	}
	top = Math.max(4, Math.min(vh - h - 4, top));
	const left = Math.max(4, Math.min(vw - w - 4, r.left + r.width / 2 - w / 2));
	return { left: Math.round(left), top: Math.round(top), below };
}

export function installTooltips(doc: Document = document): () => void {
	let tip: HTMLDivElement | null = null;
	let target: Element | null = null;
	let timer: ReturnType<typeof setTimeout> | null = null;

	function clear(): void {
		if (timer) clearTimeout(timer);
		timer = null;
	}

	function restoreTitle(el: Element | null): void {
		const t = el?.getAttribute('data-tip-title');
		if (el && t !== null && t !== undefined) {
			el.setAttribute('title', t);
			el.removeAttribute('data-tip-title');
		}
	}

	function hide(): void {
		clear();
		tip?.remove();
		tip = null;
		restoreTitle(target);
		target = null;
	}

	function show(el: Element, text: string): void {
		tip?.remove();
		const box = doc.createElement('div');
		box.className = 'app-tip';
		box.setAttribute('role', 'tooltip');
		box.setAttribute('data-testid', 'app-tip');
		box.textContent = text;
		const host = el.closest('dialog[open]') ?? doc.body;
		host.appendChild(box);
		const win = doc.defaultView ?? window;
		const p = placeTip(el.getBoundingClientRect(), box.offsetWidth, box.offsetHeight, win.innerWidth, win.innerHeight);
		box.style.setProperty('left', `${p.left}px`);
		box.style.setProperty('top', `${p.top}px`);
		box.classList.toggle('below', p.below);
		tip = box;
	}

	/** Start a tooltip for a control: the native title waits, and the label shows after delay ms. */
	function arm(el: Element, delay: number): void {
		const text = tipText(el);
		if (!text) return;
		if (target !== el) hide();
		target = el;
		const title = el.getAttribute('title');
		if (title !== null) {
			el.setAttribute('data-tip-title', title);
			el.removeAttribute('title');
		}
		clear();
		if (delay <= 0) show(el, text);
		else timer = setTimeout(() => target === el && el.isConnected && show(el, text), delay);
	}

	function find(t: EventTarget | null): Element | null {
		return t instanceof Element ? t.closest(SELECTOR) : null;
	}

	function onOver(e: PointerEvent): void {
		if (e.pointerType === 'touch') return;
		const el = find(e.target);
		if (el && el !== target) arm(el, HOVER_MS);
	}

	function onOut(e: PointerEvent): void {
		if (!target) return;
		const to = e.relatedTarget;
		if (to instanceof Node && target.contains(to)) return;
		if (find(e.target) === target) hide();
	}

	function onFocus(e: FocusEvent): void {
		const el = find(e.target);
		if (el && el.matches(':focus-visible')) arm(el, 0);
	}

	function onBlur(e: FocusEvent): void {
		if (target && find(e.target) === target) hide();
	}

	let pressTimer: ReturnType<typeof setTimeout> | null = null;
	function onTouchStart(e: TouchEvent): void {
		const el = find(e.target);
		if (!el || !tipText(el)) return;
		if (pressTimer) clearTimeout(pressTimer);
		pressTimer = setTimeout(() => arm(el, 0), PRESS_MS);
	}
	function onTouchEnd(): void {
		if (pressTimer) clearTimeout(pressTimer);
		pressTimer = null;
		// The label of a long press stays a moment, then goes.
		if (tip) setTimeout(hide, 1200);
	}

	function onKey(e: KeyboardEvent): void {
		if (e.key === 'Escape' && tip) hide();
	}

	function onDown(): void {
		hide();
	}

	const opts = { capture: true, passive: true } as const;
	doc.addEventListener('pointerover', onOver, opts);
	doc.addEventListener('pointerout', onOut, opts);
	doc.addEventListener('pointerdown', onDown, opts);
	doc.addEventListener('focusin', onFocus, true);
	doc.addEventListener('focusout', onBlur, true);
	doc.addEventListener('keydown', onKey, true);
	doc.addEventListener('scroll', hide, opts);
	doc.addEventListener('touchstart', onTouchStart, opts);
	doc.addEventListener('touchend', onTouchEnd, opts);
	doc.addEventListener('touchcancel', onTouchEnd, opts);
	return () => {
		hide();
		doc.removeEventListener('pointerover', onOver, opts);
		doc.removeEventListener('pointerout', onOut, opts);
		doc.removeEventListener('pointerdown', onDown, opts);
		doc.removeEventListener('focusin', onFocus, true);
		doc.removeEventListener('focusout', onBlur, true);
		doc.removeEventListener('keydown', onKey, true);
		doc.removeEventListener('scroll', hide, opts);
		doc.removeEventListener('touchstart', onTouchStart, opts);
		doc.removeEventListener('touchend', onTouchEnd, opts);
		doc.removeEventListener('touchcancel', onTouchEnd, opts);
	};
}
