const API_URL = 'https://www.youtube.com/iframe_api';
const READY_TIMEOUT_MS = 10000;

export interface YouTubeControls {
	play(): void;
	pause(): void;
	seek(s: number): void;
	setVolume(v: number): void;
	setMuted(m: boolean): void;
	setRate(r: number): void;
	currentTime(): number;
	destroy(): void;
}

export interface YouTubeEvents {
	ready(duration: number): void;
	playing(value: boolean): void;
	error(): void;
}

export function loadIframeApi(win: Window, timeoutMs = 10000): Promise<any> {
	const w = win as any;
	if (w.YT?.Player) return Promise.resolve(w.YT);
	return new Promise((resolve, reject) => {
		const fail = () => reject(new Error('No se pudo cargar la API de YouTube'));
		const timer = setTimeout(fail, timeoutMs);
		w.onYouTubeIframeAPIReady = () => {
			clearTimeout(timer);
			resolve(w.YT);
		};
		const script = win.document.createElement('script');
		script.src = API_URL;
		script.onerror = fail;
		win.document.head.append(script);
	});
}

export async function createPlayer(el: HTMLElement, videoId: string, on: YouTubeEvents): Promise<YouTubeControls> {
	const YT = await loadIframeApi(window);
	// YouTube sustituye este nodo por su iframe; `el` sigue siendo nuestro.
	const mount = el.appendChild(document.createElement('div'));
	// El iframe puede estar bloqueado aunque la API cargue, y la duración llegar tarde.
	let waitDuration: ReturnType<typeof setInterval> | undefined;
	const waitReady = setTimeout(() => on.error(), READY_TIMEOUT_MS);
	const onReady = () => {
		clearTimeout(waitReady);
		on.ready(player.getDuration());
		if (player.getDuration() > 0) return;
		waitDuration = setInterval(() => {
			const duration = player.getDuration();
			if (duration <= 0) return;
			clearInterval(waitDuration);
			on.ready(duration);
		}, 250);
	};
	const player = new YT.Player(mount, {
		videoId,
		width: '100%',
		height: '100%',
		playerVars: { controls: 0, rel: 0, playsinline: 1 },
		events: {
			onReady,
			onStateChange: (event: { data: number }) => on.playing(event.data === YT.PlayerState.PLAYING),
			onError: () => on.error(),
		},
	});
	return {
		play: () => player.playVideo(),
		pause: () => player.pauseVideo(),
		seek: (s) => player.seekTo(s, true),
		setVolume: (v) => player.setVolume(v),
		setMuted: (m) => (m ? player.mute() : player.unMute()),
		setRate: (r) => player.setPlaybackRate(r),
		currentTime: () => player.getCurrentTime() ?? 0,
		destroy: () => {
			clearTimeout(waitReady);
			clearInterval(waitDuration);
			player.destroy();
		},
	};
}
