"""Decodarea parolelor salvate de programul de gestiune (TN).

Implementarea reala foloseste constantele formatului proprietar al producatorului TN si NU este publicata
in aceasta copie demonstrativa. In lipsa ei, conexiunea la baza se configureaza manual
(utilizator si parola Firebird), din ecranul „Conexiunea la baza TN”.
"""
from __future__ import annotations

_ERROR = "Preluarea automata a parolei din Tn.ini nu este inclusa in copia publica. Completeaza conexiunea manual."


def decode_database_password(raw):
    raise ValueError(_ERROR)


def decode_ini_password(value):
    raise ValueError(_ERROR)
