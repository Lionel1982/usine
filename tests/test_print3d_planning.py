"""24/12 (support d'etagere, ticket): a request with millimetres was planned as an image-to-3D
generation (an unrelated object got made), and the print tools received no mesh. Generic guards, not a scripted plan."""
from usine import capability_resolver as cr

C = ("Fais-moi un support d'etagere en equerre a imprimer en 3D : 60 mm de long a plat, 50 mm de haut, 40 mm de large, "
     "4 mm d'epaisseur, avec deux trous de vis de 5 mm sur chaque branche. Donne-moi un fichier STL pret pour le slicer.")


def names(text):
    return [n.capability for n in cr.decompose(text)]


def test_dimensioned_part_is_drawn_not_generated():
    got = names(C)
    assert "3d.cad_part" in got and "3d.generate" not in got


def test_figurine_still_needs_generation():
    got = names("Cree une figurine 3D d'character manga de 20 cm, fichier STL.")
    assert "3d.generate" in got and "3d.cad_part" not in got


def test_box_with_lid_is_a_cad_part():
    assert "3d.cad_part" in names("Une petite boite en deux pieces, une cuve de 60 mm et son couvercle.")


def test_cad_part_is_served_by_the_scad_capability():
    from usine import capability_taxonomy as tax
    assert tax.C["3d.cad_part"]["satisfied_by"] == ["3d.parametric.scad"]
