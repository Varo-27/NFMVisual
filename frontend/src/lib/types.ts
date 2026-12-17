export type ReferenceType = 'episodio' | 'libro' | 'articulo';

export interface Reference {
	t: number;
	type: ReferenceType;
	title: string;
	url?: string;
}

export interface Segment {
	start: number;
	end: number;
	speaker: string;
	text: string;
}

export interface Episode {
	videoId: string;
	title: string;
	references: Reference[];
	transcript: Segment[];
}
