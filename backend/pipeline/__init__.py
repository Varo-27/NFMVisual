"""Jobs que corren en la GPU: transcripción (Whisper + pyannote) y análisis (Qwen).

No tienen claves ni acceso a internet: leen un lote preparado por el orquestador
y dejan JSON en su carpeta de salida.
"""
