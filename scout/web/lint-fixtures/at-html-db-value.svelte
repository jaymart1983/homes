<!-- This file must fail eslint (work package M6): a component shows a database value with {@html}. -->
<script lang="ts">
	let { row }: { row: { subject: string } } = $props();
</script>

<h2>{@html row.subject}</h2>
