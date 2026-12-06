"""Tests unitaires (sans base de données) : python -m pytest app/tests"""
from atelier.import_excel import mois_de, norm, qte_depuis_formule


def test_quantite_depuis_formule():
    assert qte_depuis_formule("=3*7", 7) == 3
    assert qte_depuis_formule("=19*3", 3) == 19          # 19 berlingots à 3 €
    assert qte_depuis_formule("=15+10") == 2
    assert qte_depuis_formule("=12*8+4", 8) == 13
    assert qte_depuis_formule("=13-2.6") == 1
    assert qte_depuis_formule("=5.6*2+5.6+5.6", 5.6) == 4
    assert qte_depuis_formule(42) is None


def test_mois_et_normalisation():
    assert mois_de("SEPT.") == 9 and mois_de("NOVEM.") == 11 and mois_de("DECEM") == 12
    assert norm("  Brosse à DENTS ") == "brosse a dents"
