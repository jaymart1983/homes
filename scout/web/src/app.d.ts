// See https://svelte.dev/docs/kit/types#app.d.ts
declare global {
	namespace App {
		interface PageState {
			/** The listing id of the open photo overlay (lib/listing/Gallery.svelte). Back closes the overlay. */
			photos?: number;
		}
	}
}

export {};
