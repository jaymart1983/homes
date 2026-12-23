<!-- This file must fail the lint. It proves that a link with a target needs rel="noopener noreferrer". -->
<script lang="ts">
	let { rel }: { rel: string } = $props();
</script>

<a href="https://example.org/" target="_blank" rel="noopener">No noreferrer</a>
<a href="https://example.org/" target="_blank" rel="noreferrer">No noopener</a>
<a href="https://example.org/" target="_blank">No rel</a>
<a href="https://example.org/" target="_blank" {rel}>A rel that is not a fixed text</a>
