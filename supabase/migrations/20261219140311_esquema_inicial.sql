create table public.episodios (
  id bigint generated always as identity primary key,
  numero integer unique,
  titulo text not null,
  youtube_id text not null unique,
  transcripcion_ruta text
);

create table public.referencias (
  id bigint generated always as identity primary key,
  episodio_id bigint not null references public.episodios (id) on delete cascade,
  segundo integer not null check (segundo >= 0),
  episodio_citado_id bigint references public.episodios (id) on delete set null,
  mencion text,
  estado text not null default 'dudosa' check (estado in ('dudosa', 'confirmada'))
);

create index referencias_episodio_id_idx on public.referencias (episodio_id, segundo);
create index referencias_episodio_citado_id_idx on public.referencias (episodio_citado_id);

alter table public.episodios enable row level security;
alter table public.referencias enable row level security;

revoke all on public.episodios, public.referencias from anon, authenticated;
grant select on public.episodios, public.referencias to anon, authenticated;
grant all on public.episodios, public.referencias to service_role;

create policy "lectura publica de episodios" on public.episodios
  for select to anon, authenticated using (true);

create policy "lectura publica de referencias confirmadas" on public.referencias
  for select to anon, authenticated using (estado = 'confirmada');

insert into storage.buckets (id, name, public)
values ('transcripciones', 'transcripciones', true);
