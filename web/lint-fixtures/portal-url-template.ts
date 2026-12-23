// This file must fail the lint. It proves that the portal link rule reads a template text.
export function page(path: string): string {
	return `https://www.redfin.com${path}`;
}
