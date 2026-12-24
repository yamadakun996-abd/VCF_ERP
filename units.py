"""Conversion d'unités (matières premières / recettes) — VCF.

Principe : UN seul stock réel par matière, exprimé dans l'unité de stockage du produit
(products.unit). Les quantités d'une recette peuvent être saisies dans une autre unité
COMPATIBLE (g ↔ kg, ml ↔ cl ↔ L) ; elles sont converties vers l'unité de stock AVANT
toute comparaison ou déduction. Aucun stock n'est dupliqué.
Unités incompatibles (ex. kg ↔ L, kg ↔ pièce) : UnitError (jamais de conversion devinée).
"""

class UnitError(ValueError):
    pass

# alias normalisé -> (famille, facteur vers l'unité de base de la famille, libellé canonique)
_TABLE = {
    "mg": ("masse", 0.001, "mg"),
    "g": ("masse", 1.0, "g"), "gr": ("masse", 1.0, "g"), "gramme": ("masse", 1.0, "g"), "grammes": ("masse", 1.0, "g"),
    "kg": ("masse", 1000.0, "kg"), "kgs": ("masse", 1000.0, "kg"), "kilo": ("masse", 1000.0, "kg"),
    "kilos": ("masse", 1000.0, "kg"), "kilogramme": ("masse", 1000.0, "kg"), "kilogrammes": ("masse", 1000.0, "kg"),
    "ml": ("volume", 1.0, "ml"), "millilitre": ("volume", 1.0, "ml"), "millilitres": ("volume", 1.0, "ml"),
    "cl": ("volume", 10.0, "cl"),
    "l": ("volume", 1000.0, "L"), "lt": ("volume", 1000.0, "L"), "litre": ("volume", 1000.0, "L"), "litres": ("volume", 1000.0, "L"),
}
_COUNT = {"u", "unite", "unité", "unites", "unités", "piece", "pièce", "pieces", "pièces", "pc", "pcs"}


def _norm(u):
    return (u or "").strip().lower().replace(".", "")


def unit_info(u):
    """(famille, facteur, libellé) ou None si l'unité est inconnue (ex. « sac »)."""
    k = _norm(u)
    if k in _TABLE:
        return _TABLE[k]
    if k in _COUNT:
        return ("unité", 1.0, "unité")
    return None


def convert(qty, from_unit, to_unit):
    """Convertit `qty` de `from_unit` vers `to_unit`. Unité vide ou identique : inchangé."""
    q = float(qty)
    a, b = _norm(from_unit), _norm(to_unit)
    if not a or not b or a == b:
        return q
    ia, ib = unit_info(from_unit), unit_info(to_unit)
    if ia is None or ib is None or ia[0] != ib[0]:
        raise UnitError(f"unités incompatibles : « {from_unit} » → « {to_unit} »")
    return round(q * ia[1] / ib[1], 9)


def fmt_qty(q, max_dec=3):
    q = round(float(q), max_dec)
    return str(int(q)) if q == int(q) else f"{q:.{max_dec}f}".rstrip("0").rstrip(".")
