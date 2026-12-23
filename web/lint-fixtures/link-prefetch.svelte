<!-- This file must fail the lint. It proves that a component cannot add a prefetch link. -->
<svelte:head>
	<link rel="prefetch" href="https://example.org/" />
</svelte:head>
