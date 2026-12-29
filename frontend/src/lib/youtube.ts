const API_URL = 'https://www.youtube.com/iframe_api';
const TIMEOUT_MS = 10000;

export interface YouTubeControls {
	play(): void;
	pause(): void;
	seek(seconds: number): void;
	setVolume(volume: number): void;
	setMuted(muted: boolean): void;
	setRate(rate: number): void;
	currentTime(): number;
	destroy(): void;
}

export interface YouTubeEvents {
	ready(duration: number): void;
	playing(value: boolean): void;
	error(): void;
}

function loadIframeApi(): Promise<any> {
	const youtubeWindow = window as any;
	if (youtubeWindow.YT?.Player) return Promise.resolve(youtubeWindow.YT);
	return new Promise((resolve, reject) => {
		const fail = () => reject(new Error('No se pudo cargar la API de YouTube'));
		const timer = setTimeout(fail, TIMEOUT_MS);
		youtubeWindow.onYouTubeIframeAPIReady = () => {
			clearTimeout(timer);
			resolve(youtubeWindow.YT);
		};
		const script = document.createElement('script');
		script.src = API_URL;
		script.onerror = fail;
		document.head.append(script);
	});
}

export async function createPlayer(container: HTMLElement, videoId: string, handlers: YouTubeEvents): Promise<YouTubeControls> {
	const YT = await loadIframeApi();
	// YouTube sustituye este nodo por su iframe; `container` sigue siendo nuestro.
	const mount = container.appendChild(document.createElement('div'));
	// El iframe puede estar bloqueado aunque la API cargue, y la duración llegar tarde.
	let durationTimer: ReturnType<typeof setInterval> | undefined;
	const readyTimeout = setTimeout(() => handlers.error(), TIMEOUT_MS);
	const onReady = () => {
		clearTimeout(readyTimeout);
		handlers.ready(player.getDuration());
		if (player.getDuration() > 0) return;
		durationTimer = setInterval(() => {
			const duration = player.getDuration();
			if (duration <= 0) return;
			clearInterval(durationTimer);
			handlers.ready(duration);
		}, 250);
	};
	const player = new YT.Player(mount, {
		videoId,
		width: '100%',
		height: '100%',
		playerVars: { controls: 0, rel: 0, playsinline: 1 },
		events: {
			onReady,
			onStateChange: (event: { data: number }) => handlers.playing(event.data === YT.PlayerState.PLAYING),
			onError: () => handlers.error(),
		},
	});
	return {
		play: () => player.playVideo(),
		pause: () => player.pauseVideo(),
		seek: (seconds) => player.seekTo(seconds, true),
		setVolume: (volume) => player.setVolume(volume),
		setMuted: (muted) => (muted ? player.mute() : player.unMute()),
		setRate: (rate) => player.setPlaybackRate(rate),
		currentTime: () => player.getCurrentTime() ?? 0,
		destroy: () => {
			clearTimeout(readyTimeout);
			clearInterval(durationTimer);
			player.destroy();
		},
	};
}
