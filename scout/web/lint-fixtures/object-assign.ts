// This file must fail the lint. It proves that the object key rule is active.
export function show(el: HTMLElement, value: string): void {
	Object.assign(el, { innerHTML: value });
}
