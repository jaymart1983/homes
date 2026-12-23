// This file must fail the lint. It proves that the insertAdjacentHTML rule is active.
export function show(el: HTMLElement, value: string): void {
	el.insertAdjacentHTML('beforeend', value);
}
