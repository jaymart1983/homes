<!-- Old Mail path. Mail is gone (AiR rebuild). The page opens the map.
	The route stays until lib/mail is deleted, because lib/mail still names it. -->
<script lang="ts">
	import Redirect from '../../../lib/admin/Redirect.svelte';
</script>

<Redirect to="/" keepQuery={false} />
