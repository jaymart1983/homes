// This file must fail the lint. It proves that the parseFromString rule is active.
export function parse(value: string): Document {
	return new DOMParser().parseFromString(value, 'text/html');
}
