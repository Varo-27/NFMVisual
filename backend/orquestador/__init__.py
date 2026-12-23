"""Orquestador: mantiene la lista de episodios y mueve cada uno por el pipeline.

Corre en una máquina con internet y acceso a la base de datos (este PC). Cada
ejecución mira el estado en la base de datos, avanza lo que puede y termina; no
se queda esperando. Ver docs/continuar.md.
"""
