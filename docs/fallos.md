# Fallos por revisar

Anotados el 2026-12-28. Al arreglar uno, borrarlo de aquí.

## Nombres mal puestos en el lote `20261224-190941`

Las voces están bien separadas y las huellas son correctas: lo que falla es el nombre
que pone Qwen. Comprobado con los saludos y las despedidas de cada episodio. El lote
sigue sin recoger; al recogerlo, estos nombres entran como `dudosa`.

| Episodio | Voz | Qwen puso | Quién es | Cómo se sabe |
|---|---|---|---|---|
| `Ef_shXFgbbM` | `SPEAKER_00` | Eduardo Saldaña (0,9) | Jara Monter | responde al saludo a Jara (1:01) y dice «que comentaba antes Edu» (2:05:45) |
| `lRMXRu3aGlg` | `SPEAKER_00` | Alba Leiva (1,0) | Lola Ilina | responde a «¿Qué tal estás, Lola?» (1:45) y dice «nos contaba Alba» (1:20:19) |
| `lRMXRu3aGlg` | `SPEAKER_01` | Lola Ilina (1,0) | Alba Leiva | responde a «¿Qué tal, Alba?» (1:55) |
| `lRMXRu3aGlg` | `SPEAKER_03` | «El presentador del programa» (1,0) | Fernando Arancón | sale en la descripción y su voz coincide con la de los otros dos episodios que presenta |

Sin nombre, pero reconocibles por la voz o el contexto:

| Episodio | Voz | Quién es |
|---|---|---|
| `Ef_shXFgbbM` | `SPEAKER_02` | Eduardo Saldaña |
| `Ef_shXFgbbM` | `SPEAKER_03` | Fernando Arancón |
| `YZ_M_1F78Cg` | `SPEAKER_01` | Fernando Arancón |
| `eI2hJ16zOt0` | `SPEAKER_01` | Alba Leiva (solo por la voz) |

Los otros 5 nombres que puso están bien. Para corregirlos, después de `recoger`:

```
.venv/bin/python -m backend.orquestador voces Ef_shXFgbbM SPEAKER_00 "Jara Monter"
```

La confianza de Qwen no sirve de garantía: tres de los cuatro fallos llevaban un 1,0.

## Código

- **Si la voz y Qwen no coinciden, gana Qwen** (`identify_speakers`, en
  `backend/pipeline/analizar.py`), aunque la voz sea de alguien ya confirmado. Debería
  ganar la voz y quedar `dudosa`.
- **Se aceptan descripciones como nombre** (`validate_name_assignments`, en `analizar.py`, y
  `save_analysis`, en `backend/orquestador/pasos.py`). Al recoger el lote se crearía
  una persona llamada «El presentador del programa». Conviene arreglarlo antes.
- **Los reintentos se cuentan dos veces** (`submit_batch` y `_record_job_failure`, en `pasos.py`): uno al
  enviar y otro al fallar, así que un trabajo queda en `error` al segundo envío fallido
  y no al tercero, como dice `MAX_ATTEMPTS`. Si falla la descarga del audio solo se
  cuenta una vez, y ahí está bien.
