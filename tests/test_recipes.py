import json
import zipfile

import pytest

from brain.recipes import Recipes, find_jar

R = "data/minecraft/recipe/"
T = "data/minecraft/tags/item/"


def trim(name, block):
    t = f"minecraft:{name}_armor_trim_smithing_template"
    return {f"{R}{name}.json": {"type": "minecraft:crafting_shaped", "key": {"#": "minecraft:diamond", "C": block, "S": t},
                                "pattern": ["#S#", "#C#", "###"], "result": {"count": 2, "id": t}},
            f"{R}{name}_trim.json": {"type": "minecraft:smithing_trim", "addition": "#minecraft:trim_materials",
                                     "base": "#minecraft:trimmable_armor", "pattern": f"minecraft:{name}", "template": t}}


@pytest.fixture
def recipes(tmp_path):
    files = {
        f"{T}planks.json": {"values": [f"minecraft:{w}_planks" for w in ("oak", "spruce", "birch", "jungle")]},
        f"{T}trim_materials.json": {"values": ["minecraft:iron_ingot", "minecraft:gold_ingot"]},
        f"{R}bread.json": {"type": "minecraft:crafting_shaped", "key": {"#": "minecraft:wheat"}, "pattern": ["###"],
                           "result": {"id": "minecraft:bread"}},
        f"{R}stick.json": {"type": "minecraft:crafting_shaped", "key": {"#": "#minecraft:planks"}, "pattern": ["#", "#"],
                           "result": {"count": 4, "id": "minecraft:stick"}},
        f"{R}iron_ingot_from_smelting_raw_iron.json": {"type": "minecraft:smelting", "cookingtime": 200,
                                                       "ingredient": "minecraft:raw_iron", "result": {"id": "minecraft:iron_ingot"}},
        f"{R}iron_ingot_from_blasting_raw_iron.json": {"type": "minecraft:blasting", "cookingtime": 100,
                                                       "ingredient": "minecraft:raw_iron", "result": {"id": "minecraft:iron_ingot"}},
        f"{R}iron_ingot_from_iron_block.json": {"type": "minecraft:crafting_shapeless", "ingredients": ["minecraft:iron_block"],
                                                "result": {"count": 9, "id": "minecraft:iron_ingot"}},
        f"{R}netherite_sword.json": {"type": "minecraft:smithing_transform", "template": "minecraft:netherite_upgrade_smithing_template",
                                     "base": "minecraft:diamond_sword", "addition": "minecraft:netherite_ingot",
                                     "result": {"id": "minecraft:netherite_sword"}},
        **trim("coast", "minecraft:cobblestone"), **trim("dune", "minecraft:sandstone"), **trim("eye", "minecraft:end_stone"),
    }
    jar = tmp_path / "server.jar"
    with zipfile.ZipFile(jar, "w") as z:
        for name, data in files.items():
            z.writestr(name, json.dumps(data))
    return Recipes.load(jar)


def test_shaped_recipes_read_like_a_grid(recipes):
    assert recipes.lookup("bread") == "Bread: crafting table, one row: 3 wheat. Uses 3 wheat; makes 1."
    assert recipes.lookup("sticks") == ("Stick: crafting table (or the 2x2 grid in your inventory), top row: planks (any kind); "
                                        "bottom row: planks (any kind). Uses 2 planks (any kind); makes 4.")


def test_furnace_ways_merge_and_unpacking_a_block_comes_last(recipes):
    text = recipes.lookup("iron ingot")
    assert text.startswith("Iron ingot: Furnace or blast furnace, put in raw iron")
    assert text.endswith("put 1 iron block anywhere in the crafting grid (the inventory grid works too); makes 9.")


def test_copying_trim_templates_is_one_answer_with_what_changes(recipes):
    text = recipes.lookup("how do I copy an armour trim")
    assert text.startswith("There are 3 kinds of armor trim smithing template, all made the same way "
                           "(to copy one, you need the one you have).")
    assert "middle row: diamond, cobblestone, diamond" in text and "Uses 7 diamond" in text and "makes 2" in text
    assert "cobblestone for coast, sandstone for dune, end stone for eye" in text
    assert "trim material (iron ingot or gold ingot)" in text


def test_smithing_and_unknown_items(recipes):
    assert recipes.lookup("netherite sword") == ("Netherite sword: smithing table with netherite upgrade smithing template, "
                                                 "diamond sword and netherite ingot.")
    assert recipes.lookup("diamond") is None and recipes.lookup("the") is None


@pytest.mark.skipif(find_jar() is None, reason="no server jar on this machine")
def test_the_real_server_jar_has_the_recipes_we_rely_on():
    real = Recipes.load()
    assert len(real) > 1000
    assert "3 iron ingot" in real.lookup("bucket")
    assert "1 feather, 1 copper ingot, 1 stick" in real.lookup("brush")
