<script lang="ts">
	import Pause from '@lucide/svelte/icons/pause';
	import Play from '@lucide/svelte/icons/play';
	import RotateCcw from '@lucide/svelte/icons/rotate-ccw';
	import RotateCw from '@lucide/svelte/icons/rotate-cw';
	import Volume2 from '@lucide/svelte/icons/volume-2';
	import VolumeX from '@lucide/svelte/icons/volume-x';
	import { formatTime } from '../lib/time';

	interface Props {
		playing: boolean;
		ready: boolean;
		time: number;
		duration: number;
		volume: number;
		muted: boolean;
		rate: number;
		onToggle: () => void;
		onSkip: (delta: number) => void;
		onVolume: (volume: number) => void;
		onMute: () => void;
		onRate: () => void;
	}
	let { playing, ready, time, duration, volume, muted, rate, onToggle, onSkip, onVolume, onMute, onRate }: Props =
		$props();
</script>

<div class="row">
	<button class="skip" onclick={() => onSkip(-10)} disabled={!ready} aria-label="Retroceder 10 segundos">
		<RotateCcw size={30} strokeWidth={1.6} /><span>10</span>
	</button>
	<button class="play" onclick={onToggle} disabled={!ready} aria-label={playing ? 'Pausar' : 'Reproducir'}>
		{#if playing}<Pause size={24} fill="currentColor" />{:else}<Play size={24} fill="currentColor" />{/if}
	</button>
	<button class="skip" onclick={() => onSkip(10)} disabled={!ready} aria-label="Avanzar 10 segundos">
		<RotateCw size={30} strokeWidth={1.6} /><span>10</span>
	</button>
	<span class="time">{formatTime(time)} <em>/ {formatTime(duration)}</em></span>
	<div class="volume">
		<input
			type="range"
			min="0"
			max="100"
			value={muted ? 0 : volume}
			disabled={!ready}
			aria-label="Volumen"
			oninput={(event) => onVolume(Number(event.currentTarget.value))}
		/>
		<button onclick={onMute} disabled={!ready} aria-label={muted ? 'Activar sonido' : 'Silenciar'}>
			{#if muted}<VolumeX size={20} />{:else}<Volume2 size={20} />{/if}
		</button>
	</div>
	<button class="rate" onclick={onRate} disabled={!ready} aria-label="Velocidad">{rate}×</button>
</div>

<style>
	.row {
		display: flex;
		align-items: center;
		gap: 0.6rem;
	}
	button {
		display: grid;
		place-items: center;
		border: 0;
		background: none;
		padding: 0;
		cursor: pointer;
	}
	button:disabled {
		opacity: 0.4;
		cursor: default;
	}
	.skip {
		position: relative;
		width: 44px;
		height: 44px;
	}
	.skip span {
		position: absolute;
		top: 17px;
		font-size: 9px;
		font-weight: 700;
	}
	.play {
		width: 58px;
		height: 58px;
		border-radius: 50%;
		background: var(--accent);
		color: var(--bg);
	}
	.time {
		margin-left: 0.5rem;
		font-variant-numeric: tabular-nums;
	}
	.time em {
		font-style: normal;
		color: var(--soft);
	}
	.volume {
		margin-left: auto;
		display: flex;
		align-items: center;
		gap: 0.4rem;
	}
	.volume button {
		width: 36px;
		height: 36px;
	}
	.volume input {
		width: 0;
		opacity: 0;
		accent-color: var(--accent);
		transition: width 0.15s, opacity 0.15s;
	}
	.volume:hover input,
	.volume:focus-within input {
		width: 6rem;
		opacity: 1;
	}
	.rate {
		min-width: 3.4rem;
		padding: 0.25rem 0.5rem;
		border: 1px solid var(--track);
		border-radius: 10px;
		font-variant-numeric: tabular-nums;
	}
	@media (prefers-reduced-motion: reduce) {
		.volume input {
			transition: none;
		}
	}
</style>
