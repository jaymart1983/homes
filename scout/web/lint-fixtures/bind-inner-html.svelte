<!-- This file must fail the lint. It proves that the bind:innerHTML rule is active. -->
<script lang="ts">
	let { value }: { value: string } = $props();
</script>

<div contenteditable="true" bind:innerHTML={value}></div>
