<script lang="ts">
	import PanelRightClose from '@lucide/svelte/icons/panel-right-close';
	import PanelRightOpen from '@lucide/svelte/icons/panel-right-open';
	import type { Snippet } from 'svelte';

	let { children } = $props<{ children: Snippet }>();
	let collapsed = $state(false);
</script>

<aside class:collapsed>
	<header>
		<span>Vídeo</span>
		<button
			onclick={() => (collapsed = !collapsed)}
			aria-label={collapsed ? 'Mostrar panel' : 'Ocultar panel'}
			aria-expanded={!collapsed}
		>
			{#if collapsed}<PanelRightOpen size={20} />{:else}<PanelRightClose size={20} />{/if}
		</button>
	</header>
	<!-- Se aparta sin desmontar: si el iframe desaparece, se corta el audio. -->
	<div class="content" inert={collapsed}>
		{@render children()}
	</div>
</aside>

<style>
	aside {
		display: flex;
		flex-direction: column;
		gap: 0.6rem;
		width: 23rem;
		flex-shrink: 0;
		padding: 0.9rem 1rem 0;
		overflow: hidden;
		background: var(--side);
		border-left: 1px solid var(--line);
	}
	aside.collapsed {
		width: 4rem;
	}
	header {
		display: flex;
		justify-content: space-between;
		align-items: center;
		font-weight: 600;
	}
	.collapsed header span {
		display: none;
	}
	button {
		display: grid;
		place-items: center;
		width: 2rem;
		height: 2rem;
		flex-shrink: 0;
		padding: 0;
		background: none;
		border: 0;
		border-radius: 10px;
		cursor: pointer;
	}
	button:hover {
		background: var(--now);
	}
	.content {
		display: flex;
		flex-direction: column;
		gap: 1rem;
		flex: 1;
		min-height: 0;
		width: calc(23rem - 2rem - 1px);
	}
	.collapsed .content {
		visibility: hidden;
	}
</style>
