from brain.knowledge import Knowledge


def test_shipped_items_load_and_have_where():
    k = Knowledge.load()
    assert "diamond" in k.keys() and "ancient_debris" in k.keys()
    for key in k.keys():
        assert k.lookup(key), key


def test_lookup_accepts_aliases_plurals_and_spaces():
    k = Knowledge.load()
    assert k.lookup("diamonds").startswith("diamond: Deep underground")
    assert k.lookup("Netherite Scrap").startswith("ancient debris:")
    assert k.lookup("blaze rods").startswith("blaze rod:")
    assert k.lookup("ancient debris").startswith("ancient debris:")
    assert k.lookup("unobtainium") is None


def test_diamond_facts_are_the_modern_ones():
    facts = Knowledge.load().lookup("diamond")
    assert "Y -59" in facts and "Iron pickaxe" in facts
