<!-- Deep link /a/<area slug> (DL-01): the map fitted to the area. -->
<script lang="ts">
	import { page } from '$app/state';
	import { areaTarget, parseSlug } from '../../../../lib/links/deeplink';
	import Go from '../../Go.svelte';

	const slug = parseSlug(page.params.slug);
	const target = slug === null ? null : areaTarget(slug);
</script>

<Go {target} what="area" />
