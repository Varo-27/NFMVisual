"""Comparaciones sin modelo de lenguaje: huellas de voz y búsqueda de episodios."""

from __future__ import annotations

import math
from collections import Counter

import numpy as np

from .comun import normalizar

PALABRAS_VACIAS = set(
    """a al algo ante con contra cual cuando de del desde donde e el ella ellos en entre era es esa
    ese eso esta este esto fue ha han hasta hay la las le les lo los mas me mi muy nada ni no nos
    o para pero por porque que se sea ser si sin sobre son su sus tambien te tiene un una uno unos
    unas y ya yo hoy como episodio episodios hablamos podcast mundo fin orden mundial vez cosa
    hemos hicimos hacer hecho otro otra dia dias""".split()
)


# ---------------------------------------------------------------- voces

# Medido en 5 episodios (estudio y dos directos): una misma persona da 0,82-0,91 y
# personas distintas como mucho 0,57.
UMBRAL_VOZ = 0.7
VENTAJA_VOZ = 0.05  # lo que tiene que sacarle a la segunda persona más parecida
ATIPICA = 0.35  # una huella que se parece menos que esto (mediana) a las demás de su persona sobra


def _unitario(v) -> np.ndarray:
    v = np.asarray(v, dtype=np.float32)
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.where(n == 0, 1, n)


def mas_parecido(huella: list[float], candidatas: dict[str, list[float]]) -> tuple[str | None, float]:
    """La etiqueta de la huella más parecida y su similitud coseno."""
    if not candidatas:
        return None, 0.0
    etiquetas = list(candidatas)
    sims = _unitario([candidatas[e] for e in etiquetas]) @ _unitario(huella)
    i = int(sims.argmax())
    return etiquetas[i], float(sims[i])


def biblioteca(huellas: list[list[float]], fijas: list[bool], n: int = 30) -> list[list[float]]:
    """Elige hasta n huellas de una persona que cubran sus distintas voces.

    Quita las atípicas (seguramente de otra persona colada en el hablante), salvo
    las fijas, que alguien revisó escuchando. Del resto, empieza por la más central
    y va añadiendo la más distinta de las ya elegidas: así entran micros, estudios y
    directos en vez de veinte huellas casi iguales del mismo plató.
    """
    V = _unitario(huellas)
    validas = list(range(len(V)))
    if len(V) >= 3:
        sims = V @ V.T
        np.fill_diagonal(sims, np.nan)
        parecido = np.nanmedian(sims, axis=1)  # a las demás huellas, sin contarse a sí misma
        validas = [i for i in validas if fijas[i] or parecido[i] >= ATIPICA]
    V = V[validas]
    if len(V) <= n:
        return [huellas[i] for i in validas]
    sims = V @ V.T
    elegidas = [int(sims.mean(axis=1).argmax())]
    cercania = sims[elegidas[0]].copy()
    while len(elegidas) < n:
        k = int(cercania.argmin())
        elegidas.append(k)
        cercania = np.maximum(cercania, sims[k])
    return [huellas[validas[k]] for k in elegidas]


def proponer_por_voz(hablantes: dict[str, dict], personas: list[dict]) -> dict[str, dict]:
    """Empareja cada SPEAKER_XX con la persona de voz más parecida.

    personas: [{"nombre": ..., "huellas": [[...256...], ...]}], una huella por episodio
    confirmado. Se toma la más parecida de cada persona, porque la voz cambia con el
    micro y el estudio.

    Una persona solo puede ser un hablante: se asigna por orden de similitud. Devuelve
    {etiqueta: {"nombre", "similitud"}} solo para las que superan el umbral y sacan
    ventaja a la segunda opción.
    """
    etiquetas = [h for h, d in hablantes.items() if d.get("huella")]
    if not etiquetas or not personas:
        return {}
    H = _unitario([hablantes[h]["huella"] for h in etiquetas])
    puntuaciones = np.column_stack([(H @ _unitario(p["huellas"]).T).max(axis=1) for p in personas])

    propuesta: dict[str, dict] = {}
    usados_h, usados_p = set(), set()
    pares = ((sim, i, j) for (i, j), sim in np.ndenumerate(puntuaciones) if sim >= UMBRAL_VOZ)
    for sim, i, j in sorted(pares, reverse=True):
        if i in usados_h or j in usados_p:
            continue
        otras = np.delete(puntuaciones[i], j)
        if otras.size and sim - otras.max() < VENTAJA_VOZ:
            continue
        propuesta[etiquetas[i]] = {"nombre": personas[j]["nombre"], "similitud": round(float(sim), 3)}
        usados_h.add(i)
        usados_p.add(j)
    return propuesta


# ---------------------------------------------------------------- episodios

def solape(a: set, b: set) -> float:
    """Proporción de palabras que comparten dos textos (índice de Jaccard)."""
    return len(a & b) / max(len(a | b), 1)


def fichas(texto: str) -> list[str]:
    return [t for t in normalizar(texto).split() if len(t) > 2 and t not in PALABRAS_VACIAS]


class Buscador:
    """Busca episodios del catálogo combinando palabras (BM25) y significado (embeddings).

    BM25 acierta con nombres propios ("Marco Rubio"); los embeddings, cuando la
    mención y el título no comparten palabras ("la sanidad" frente a "sistema
    sanitario"). Se mezclan los dos rankings por fusión recíproca.
    """

    K1, B = 1.4, 0.75  # parámetros habituales de BM25
    RRF = 60  # suaviza la fusión de los rankings

    def __init__(self, catalogo: list[dict], vectores: list[list[float]]) -> None:
        self.catalogo = catalogo
        self.docs = [fichas(f"{e['titulo']} {e['titulo']} {e['resumen']}") for e in catalogo]
        self.tf = [Counter(d) for d in self.docs]
        n = len(self.docs)
        df = Counter(t for d in self.docs for t in set(d))
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}
        self.media = sum(len(d) for d in self.docs) / max(n, 1)
        self.vectores = _unitario(vectores)

    @staticmethod
    def texto_documento(e: dict) -> str:
        return f"{e['titulo']}. {e['resumen']}"

    def _bm25(self, consulta: str) -> np.ndarray:
        q = set(fichas(consulta))
        puntos = np.zeros(len(self.catalogo), dtype=np.float32)
        for i, (tf, doc) in enumerate(zip(self.tf, self.docs)):
            for t in q & tf.keys():
                f = tf[t]
                largo = 1 - self.B + self.B * len(doc) / self.media
                puntos[i] += self.idf[t] * f * (self.K1 + 1) / (f + self.K1 * largo)
        return puntos

    def buscar(self, consulta: str, vector: list[float], filtro, n: int = 6) -> list[dict]:
        validos = [filtro(e) for e in self.catalogo]
        bm25 = self._bm25(consulta)
        semantica = self.vectores @ _unitario(vector)
        rrf = np.zeros(len(self.catalogo), dtype=np.float32)
        for rango, i in enumerate(i for i in np.argsort(-bm25) if validos[i] and bm25[i] > 0):
            rrf[i] += 1 / (self.RRF + rango)
        for rango, i in enumerate(i for i in np.argsort(-semantica) if validos[i]):
            rrf[i] += 1 / (self.RRF + rango)
        mejores = [i for i in np.argsort(-rrf) if validos[i]][:n]
        return [
            dict(self.catalogo[i], puntuacion=round(float(rrf[i]) * 1000, 1), bm25=round(float(bm25[i]), 2),
                 semantica=round(float(semantica[i]), 3))
            for i in mejores
        ]


# ---------------------------------------------------------------- citas

def localizar_cita(cita: str, palabras: list[list]) -> tuple[float, float]:
    """Busca la cita en una lista de palabras [inicio, fin, texto].

    Devuelve (proporción de palabras de la cita encontradas en orden en la mejor
    ventana, segundo de inicio). Sirve para descartar citas inventadas y para
    afinar el segundo.
    """
    c = normalizar(cita).split()
    if not c or not palabras:
        return 0.0, palabras[0][0] if palabras else 0.0
    norm = [normalizar(w[2]) for w in palabras]
    mejor, inicio = 0.0, palabras[0][0]
    ancho = len(c) + 4
    anclas = set(c[:3])
    for i, w0 in enumerate(norm):
        if w0 not in anclas:
            continue
        j = c.index(w0)  # la cita puede empezar con una palabra mal copiada
        aciertos = 0
        for w in norm[i : i + ancho]:
            if j < len(c) and w == c[j]:
                aciertos += 1
                j += 1
            elif j + 1 < len(c) and w == c[j + 1]:
                aciertos += 1
                j += 2
        r = aciertos / len(c)
        if r > mejor:
            mejor, inicio = r, palabras[i][0]
            if r == 1.0:
                break
    return mejor, inicio
