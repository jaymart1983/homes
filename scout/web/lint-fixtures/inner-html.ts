// This file must fail the lint. It proves that the innerHTML rule is active.
export function show(el: HTMLElement, value: string): void {
	el.innerHTML = value;
}
