<!-- Deep link /l/<listing id> (DL-01): the map with the listing panel. ?view=photos and ?tab=research are kept. -->
<script lang="ts">
	import { page } from '$app/state';
	import { listingTarget, parseId } from '../../../../lib/links/deeplink';
	import Go from '../../Go.svelte';

	const id = parseId(page.params.id);
	const target = id === null ? null : listingTarget(id, page.url.searchParams.get('view'), page.url.searchParams.get('tab'));
</script>

<Go {target} what="listing" />
