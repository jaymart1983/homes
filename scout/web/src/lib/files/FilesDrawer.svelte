<!-- The Files drawer at the right edge of the map (AIR-PLAN 3.2). Stub of PR-0. Owner: stream S4 (Files). -->
<script lang="ts">
	import { filesStore } from './files.svelte';
</script>

<aside class="files-drawer" data-testid="files-drawer" data-open-file={filesStore.openId ?? ''}></aside>

<style>
	.files-drawer {
		display: none;
	}
</style>
