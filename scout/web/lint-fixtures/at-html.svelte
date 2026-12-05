<!-- This file must fail the lint. It proves that the {@html} rule is active. -->
<script lang="ts">
	let { value }: { value: string } = $props();
</script>

<p>{@html value}</p>
