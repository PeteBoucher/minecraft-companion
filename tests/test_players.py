import json
from pathlib import Path

from brain.players import Player, Roster

ROSTER = Roster([Player("BuilderAlex", "Alex"), Player(".CraftySam", "Sam", "10 years old")])


def test_call_uses_nickname_case_insensitively():
    assert ROSTER.call("BuilderAlex") == "Alex"
    assert ROSTER.call("builderalex") == "Alex"
    assert ROSTER.call(".CraftySam") == "Sam"


def test_unknown_players_keep_their_name_minus_floodgate_dot():
    assert ROSTER.call("Zed") == "Zed"
    assert ROSTER.call(".SomeBedrockKid") == "SomeBedrockKid"


def test_resolve_maps_nicknames_and_bare_bedrock_names_to_accounts():
    assert ROSTER.resolve("Sam") == ".CraftySam"
    assert ROSTER.resolve(" alex ") == "BuilderAlex"
    assert ROSTER.resolve("CraftySam") == ".CraftySam"
    assert ROSTER.resolve("BuilderAlex") == "BuilderAlex"
    assert ROSTER.resolve("Stranger") == "Stranger"


def test_describe_lists_nicknames_with_notes():
    assert ROSTER.describe() == "- Alex\n- Sam (10 years old)"


def test_load_reads_json(tmp_path):
    path = tmp_path / "players.json"
    path.write_text(json.dumps({"BuilderAlex": {"call": "Alex"}}))
    assert Roster.load(path).call("BuilderAlex") == "Alex"


def test_load_without_file_is_empty(tmp_path):
    assert Roster.load(tmp_path / "missing.json").describe() == ""


def test_example_players_file_loads():
    roster = Roster.load(Path(__file__).parent.parent / "brain" / "players.example.json")
    assert roster.call("BuilderAlex") == "Alex"
    assert roster.call(".CraftySam") == "Sam"


def test_fix_names_capitalises_known_names():
    roster = Roster([Player("BuilderAlex", "Alex"), Player(".CraftySam", "Sam")])
    assert roster.fix_names("oh man, sam and alex! kaiju?") == "oh man, Sam and Alex! kaiju?"


def test_knows_accounts_and_nicknames():
    assert ROSTER.knows("Sam") and ROSTER.knows("CraftySam") and ROSTER.knows("builderalex")
    assert not ROSTER.knows("mw")
