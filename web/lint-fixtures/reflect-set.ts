// This file must fail the lint. It proves that the Reflect.set rule is active.
export function show(el: HTMLElement, value: string): void {
	Reflect.set(el, 'innerHTML', value);
}
