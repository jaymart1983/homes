<!-- Compose (design subsystem-mail.md section 9.1, work package M7b): a new message, a reply, a forward or a draft.
     The page address names the target:
       /mail/compose                                   a new message
       /mail/compose?draft=ID                          a saved draft
       /mail/compose?thread=ID&msg=ID&mode=reply|all|forward[&a=alerts]
     The values a, box and q name the mail view to go back to. The page reads the address one time. -->
<script lang="ts">
	import { untrack } from 'svelte';
	import { page } from '$app/state';
	import Compose from '../../../lib/mail/Compose.svelte';
	import { readTarget } from '../../../lib/mail/compose';
	import { readView } from '../../../lib/mail/text';

	// The compose screen changes the page address after each save. That change must not load the draft again.
	const params = untrack(() => new URLSearchParams(page.url.search));
	const target = readTarget(params);
	const view = readView(params);
</script>

<svelte:head><title>Write mail · Scout Guide</title></svelte:head>

<main class="page">
	<Compose {target} {view} />
</main>
