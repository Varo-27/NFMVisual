<script lang="ts">
	import { onMount } from 'svelte';
	import data from '../data/episode.json';
	import { createPlayer, type YouTubeControls } from '../lib/youtube';
	import type { Episode } from '../lib/types';
	import Controls from './Controls.svelte';
	import ProgressBar from './ProgressBar.svelte';
	import Sidebar from './Sidebar.svelte';
	import Transcript from './Transcript.svelte';

	const episode = data as Episode;
	const RATES = [1, 1.25, 1.5, 2];

	let videoBox: HTMLDivElement;
	let youtube: YouTubeControls | undefined;
	let time = $state(0);
	let duration = $state(0);
	let playing = $state(false);
	let ready = $state(false);
	let failed = $state(false);
	let volume = $state(100);
	let muted = $state(false);
	let rate = $state(1);

	onMount(() => {
		let unmounted = false;
		createPlayer(videoBox, episode.videoId, {
			ready: (total) => {
				duration = total;
				ready = true;
				failed = false;
				// YouTube recuerda el volumen de otras visitas: se impone el de nuestros botones.
				youtube?.setMuted(muted);
				youtube?.setVolume(volume);
			},
			playing: (value) => (playing = value),
			error: () => {
				failed = true;
				ready = false;
			},
		}).then(
			(controls) => (unmounted ? controls.destroy() : (youtube = controls)),
			() => (failed = true),
		);
		const clockTimer = setInterval(() => {
			if (ready && youtube) time = youtube.currentTime();
		}, 250);
		return () => {
			unmounted = true;
			clearInterval(clockTimer);
			youtube?.destroy();
		};
	});

	function seek(seconds: number) {
		if (!ready) return;
		time = Math.min(Math.max(seconds, 0), duration);
		youtube?.seek(time);
	}

	function togglePlayback() {
		if (playing) youtube?.pause();
		else youtube?.play();
	}

	function setVolume(newVolume: number) {
		volume = newVolume;
		muted = newVolume === 0;
		youtube?.setVolume(newVolume);
		youtube?.setMuted(muted);
	}

	function toggleMute() {
		muted = !muted;
		if (!muted && volume === 0) setVolume(50);
		else youtube?.setMuted(muted);
	}

	function switchToNextRate() {
		rate = RATES[(RATES.indexOf(rate) + 1) % RATES.length];
		youtube?.setRate(rate);
	}
</script>

<div class="layout">
	<main>
		{#if failed}
			<p class="error" role="alert">No se pudo cargar el vídeo de YouTube</p>
		{/if}
		<p class="show">No es el fin del mundo</p>
		<h1>{episode.title}</h1>
		<ProgressBar {time} {duration} {ready} references={episode.references} onSeek={seek}>
			<Controls
				{playing}
				{ready}
				{time}
				{duration}
				{volume}
				{muted}
				{rate}
				onToggle={togglePlayback}
				onSkip={(delta) => seek(time + delta)}
				onVolume={setVolume}
				onMute={toggleMute}
				onRate={switchToNextRate}
			/>
		</ProgressBar>
	</main>
	<Sidebar>
		<div class="video" bind:this={videoBox}></div>
		<Transcript segments={episode.transcript} {time} {ready} onSeek={seek} />
	</Sidebar>
</div>

<style>
	.layout {
		display: flex;
		height: calc(100vh - var(--navbar));
	}
	main {
		flex: 1;
		min-width: 0;
		padding: 2.5rem 3.25rem;
		overflow-y: auto;
	}
	.show {
		margin: 0 0 0.5rem;
		color: var(--soft);
	}
	h1 {
		max-width: 20ch;
		margin: 0 0 1.75rem;
		font-family: var(--display);
		font-size: 2.5rem;
		line-height: 1.08;
		letter-spacing: -0.015em;
	}
	.video {
		aspect-ratio: 16 / 9;
		flex-shrink: 0;
		overflow: hidden;
		border-radius: 10px;
		background: #000;
	}
	.error {
		color: #ffa3b5;
	}
</style>
