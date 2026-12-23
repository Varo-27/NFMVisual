-- Rehace el esquema para el pipeline de dos modelos (Whisper + Qwen).
-- El esquema anterior (20261219*) no llegó a tener datos.

drop table if exists public.referencias;
drop table if exists public.episodios;

create extension if not exists vector with schema extensions;

-- Rol con el que se conecta el orquestador. Solo toca estas tablas; la contraseña
-- se pone aparte, nunca en una migración.
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'pipeline') then
    create role pipeline nologin;
  end if;
end
$$;

create table public.episodios (
  id bigint generated always as identity primary key,
  youtube_id text not null unique,
  titulo text not null,
  publicado_en date,
  duracion_s integer check (duracion_s > 0),
  descripcion text,
  -- Enlaces de la descripción, sin publicidad: [{"url": ..., "titulo": ...}]
  enlaces jsonb not null default '[]'::jsonb,
  creado_en timestamptz not null default now()
);

create index episodios_publicado_en_idx on public.episodios (publicado_en);

-- Una fila por episodio con la transcripción entera. Es json y no jsonb porque se
-- lee siempre completa y así ocupa menos.
create table public.transcripciones (
  episodio_id bigint primary key references public.episodios (id) on delete cascade,
  datos json not null,
  analisis jsonb,
  creado_en timestamptz not null default now()
);

create table public.personas (
  id bigint generated always as identity primary key,
  nombre text not null unique,
  creado_en timestamptz not null default now()
);

-- SPEAKER_XX de cada episodio y a quién corresponde. La transcripción guarda las
-- etiquetas; corregir un nombre es cambiar esta fila.
create table public.hablantes (
  id bigint generated always as identity primary key,
  episodio_id bigint not null references public.episodios (id) on delete cascade,
  etiqueta text not null,
  persona_id bigint references public.personas (id) on delete set null,
  origen text check (origen in ('voz', 'contexto', 'manual')),
  confianza real check (confianza between 0 and 1),
  segundos real,
  huella extensions.vector(256),
  estado text not null default 'dudosa' check (estado in ('dudosa', 'confirmada')),
  unique (episodio_id, etiqueta)
);

create index hablantes_persona_id_idx on public.hablantes (persona_id);

-- Libros, artículos, otros podcasts...: una fila aunque se cite en varios episodios.
create table public.obras (
  id bigint generated always as identity primary key,
  tipo text not null check (tipo in ('libro', 'articulo', 'podcast', 'video', 'pelicula', 'serie', 'informe', 'otro')),
  titulo text not null,
  autor text,
  url text unique,
  creado_en timestamptz not null default now()
);

create table public.referencias (
  id bigint generated always as identity primary key,
  episodio_id bigint not null references public.episodios (id) on delete cascade,
  segundo integer not null check (segundo >= 0),
  -- episodio: cita uno anterior; promesa: anuncia uno futuro (cumplida si tiene
  -- episodio_citado_id); obra: contenido externo.
  tipo text not null check (tipo in ('episodio', 'promesa', 'obra')),
  episodio_citado_id bigint references public.episodios (id) on delete set null,
  obra_id bigint references public.obras (id) on delete set null,
  cita text not null,
  descripcion text,
  -- Lo que extrajo el modelo: título y autor aproximados, candidatos y su elección.
  detalle jsonb not null default '{}'::jsonb,
  confianza real check (confianza between 0 and 1),
  estado text not null default 'dudosa' check (estado in ('dudosa', 'confirmada', 'descartada')),
  creado_en timestamptz not null default now(),
  constraint referencias_destino check (
    (tipo = 'obra' and episodio_citado_id is null)
    or (tipo in ('episodio', 'promesa') and obra_id is null)
  )
);

create index referencias_episodio_id_idx on public.referencias (episodio_id, segundo);
create index referencias_episodio_citado_id_idx on public.referencias (episodio_citado_id);
create index referencias_obra_id_idx on public.referencias (obra_id);

-- Estado de cada episodio en el pipeline. Repetir un paso es volver a 'pendiente'.
create table public.trabajos (
  id bigint generated always as identity primary key,
  episodio_id bigint not null references public.episodios (id) on delete cascade,
  tipo text not null check (tipo in ('transcripcion', 'analisis')),
  estado text not null default 'pendiente' check (estado in ('pendiente', 'enviado', 'hecho', 'error')),
  lote text,
  id_externo text, -- id de Slurm o PID local
  intentos integer not null default 0,
  error text,
  actualizado_en timestamptz not null default now(),
  unique (episodio_id, tipo)
);

create index trabajos_tipo_estado_idx on public.trabajos (tipo, estado);

-- Acceso: nada para anon ni authenticated (todo pasa por una API propia), lectura y
-- escritura para service_role (la API) y para pipeline (el orquestador).
alter table public.episodios enable row level security;
alter table public.transcripciones enable row level security;
alter table public.personas enable row level security;
alter table public.hablantes enable row level security;
alter table public.obras enable row level security;
alter table public.referencias enable row level security;
alter table public.trabajos enable row level security;

revoke all on table public.episodios, public.transcripciones, public.personas, public.hablantes,
  public.obras, public.referencias, public.trabajos from anon, authenticated;

grant select, insert, update, delete on table public.episodios, public.transcripciones,
  public.personas, public.hablantes, public.obras, public.referencias to service_role;

grant usage on schema public, extensions to pipeline;
grant select, insert, update, delete on table public.episodios, public.transcripciones,
  public.personas, public.hablantes, public.obras, public.referencias, public.trabajos to pipeline;

create policy "pipeline gestiona episodios" on public.episodios for all to pipeline using (true) with check (true);
create policy "pipeline gestiona transcripciones" on public.transcripciones for all to pipeline using (true) with check (true);
create policy "pipeline gestiona personas" on public.personas for all to pipeline using (true) with check (true);
create policy "pipeline gestiona hablantes" on public.hablantes for all to pipeline using (true) with check (true);
create policy "pipeline gestiona obras" on public.obras for all to pipeline using (true) with check (true);
create policy "pipeline gestiona referencias" on public.referencias for all to pipeline using (true) with check (true);
create policy "pipeline gestiona trabajos" on public.trabajos for all to pipeline using (true) with check (true);
