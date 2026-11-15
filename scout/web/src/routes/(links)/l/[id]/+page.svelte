<!-- Deep link /l/<listing id> (DL-01): the map with the listing panel. ?view=photos is kept. -->
<script lang="ts">
	import { page } from '$app/state';
	import { listingTarget, parseId } from '../../../../lib/links/deeplink';
	import Go from '../../Go.svelte';

	const id = parseId(page.params.id);
	const target = id === null ? null : listingTarget(id, page.url.searchParams.get('view'));
</script>

<Go {target} what="listing" />
