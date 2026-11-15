<!-- Deep link /n/<note id> (DL-01): the Plan page with the note open. -->
<script lang="ts">
	import { page } from '$app/state';
	import { noteTarget, parseId } from '../../../../lib/links/deeplink';
	import Go from '../../Go.svelte';

	const id = parseId(page.params.id);
	const target = id === null ? null : noteTarget(id);
</script>

<Go {target} what="note" />
