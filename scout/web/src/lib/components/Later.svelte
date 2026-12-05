<!-- Placeholder for a destination that a later phase builds. -->
<script lang="ts">
	let { title, text }: { title: string; text: string } = $props();
</script>

<svelte:head><title>{title} · Scout Guide</title></svelte:head>

<main class="page">
	<h1>{title}</h1>
	<div class="card"><p class="muted">{text}</p></div>
</main>
