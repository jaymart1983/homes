// This file must fail the lint. It proves that the setHTMLUnsafe rule is active.
export function show(el: HTMLElement, value: string): void {
	el.setHTMLUnsafe(value);
}
