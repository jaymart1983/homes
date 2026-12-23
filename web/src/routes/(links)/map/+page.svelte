<!-- Deep link /map?c=<lat>,<lon>,<zoom>&layers=<list>&sel=<type>:<id> (DL-01): the map with that view. -->
<script lang="ts">
	import { page } from '$app/state';
	import { mapTarget } from '../../../lib/links/deeplink';
	import Go from '../Go.svelte';

	const target = mapTarget(page.url.searchParams);
</script>

<Go {target} what="map" />
