from brain.chat import History, clean_reply, is_addressed, split_reply


def test_addressed_by_name_any_case():
    assert is_addressed("hey steve where are diamonds", "Steve")
    assert is_addressed("STEVE!", "Steve")


def test_not_addressed_by_substring():
    assert not is_addressed("stevenson is cool", "Steve")
    assert not is_addressed("where are diamonds", "Steve")
    assert not is_addressed("pour it through a sieve", "Steve")  # one letter off, but a real word


def test_addressed_with_one_typo():
    for msg in ["Hey Stive can you see what I'm holding?", "stev come here", "steev!", "@Steve hi"]:
        assert is_addressed(msg, "Steve"), msg
    for msg in ["the stove is hot", "seven zombies", "steer the boat", "they will starve"]:
        assert not is_addressed(msg, "Steve"), msg


def test_clean_reply_strips_markdown_emoji_and_name_prefix():
    assert clean_reply("Steve: **Behold** the 🔥 crafting   table!") == "Behold the crafting table!"


def test_split_reply_keeps_short_text_on_one_line():
    assert split_reply("I am Steve. Let's go mining!") == ["I am Steve. Let's go mining!"]


def test_split_reply_breaks_on_sentences_and_caps_lines():
    text = " ".join(["This is a sentence of moderate length here."] * 20)
    lines = split_reply(text, max_line=100, max_lines=2)
    assert len(lines) == 2
    assert all(len(line) <= 100 for line in lines)
    assert all(line.endswith(".") for line in lines)


def test_split_reply_handles_one_huge_sentence():
    lines = split_reply("word " * 100, max_line=50, max_lines=5)
    assert all(len(line) <= 50 for line in lines)


def test_history_is_bounded_and_labels_speakers():
    h = History(max_messages=3)
    h.player_said("Sam", "hi")
    h.steve_said("Hello!")
    h.note("Sam joined the game")
    h.player_said("Sam", "steve?")
    msgs = h.messages()  # oldest ("Sam: hi") dropped; leading "Hello!" dropped; two user turns merged
    assert msgs == [{"role": "user", "content": "[game] Sam joined the game\nSam: steve?"}]


def test_clean_reply_unshouts_all_caps():
    assert clean_reply("I AM STEVE! LET'S GO MINING.") == "I am steve! Let's go mining."


def test_clean_reply_keeps_normal_emphasis():
    assert clean_reply("This is a TNT moment!") == "This is a TNT moment!"


def test_history_alternates_roles_for_mistral_templates():
    h = History()
    h.steve_said("Hello?")  # leading assistant turn must be dropped
    h.note("Sam joined the game")
    h.player_said("Sam", "hi steve")
    h.steve_said("Hey Sam!")
    h.player_said("Ana", "steve!")
    h.player_said("Sam", "steve help")
    roles = [m["role"] for m in h.messages()]
    assert roles == ["user", "assistant", "user"]
    assert h.messages()[0]["content"] == "[game] Sam joined the game\nSam: hi steve"
    assert h.messages()[-1]["content"] == "Ana: steve!\nSam: steve help"


def test_clean_reply_drops_echoed_tags_stage_directions_and_asides():
    raw = "[your body] *spins like a top* On my way, Sam! (don't tell the creepers)"
    assert clean_reply(raw) == "On my way, Sam!"


def test_clean_reply_keeps_short_emphasis_words():
    assert clean_reply("A statue made of *enchanted* stone!") == "A statue made of enchanted stone!"


def test_clean_reply_repairs_gaps_left_by_removed_actions():
    raw = "I’m on it, little adventurer—*slides down*, you’re way down there!"
    assert clean_reply(raw) == "I’m on it, little adventurer, you’re way down there!"


def test_clean_reply_fixes_lowercase_sentence_starts_and_i():
    raw = "*whoosh*—you’re already ahead! but i’ll catch up. what’s that?"
    assert clean_reply(raw) == "You’re already ahead! But I’ll catch up. What’s that?"


def test_clean_reply_keeps_emphasised_word_before_punctuation():
    assert clean_reply("My favourite mob is the *Creeper*!") == "My favourite mob is the Creeper!"


def test_clean_reply_turns_echoed_speaker_prefix_into_address():
    assert clean_reply("Sam: ooooh, a tough one!") == "Sam, ooooh, a tough one!"
    assert clean_reply("Steve: hello there!") == "Hello there!"


# Real ministral3 outputs from 2026-12-01 that the cleanup must handle.

def test_clean_reply_keeps_only_first_paragraph_dropping_fake_player_lines():
    raw = "Steve: my favorite mob? it’s the *piglin*—those sassy artists!\n\nSam: huh? why?!"
    assert clean_reply(raw) == "My favorite mob? It’s the piglin—those sassy artists!"


def test_clean_reply_drops_trailing_bracket_actions_even_unclosed():
    raw = "Sam: ohhh, my heart flutters for the *llama*! so majestic!\n\n[your body is standin"
    assert clean_reply(raw) == "Sam, ohhh, my heart flutters for the llama! So majestic!"
    assert clean_reply("On my way! [walking toward the crafting table, humming") == "On my way!"


def test_clean_reply_unwraps_a_fully_quoted_reply():
    raw = 'Steve: *"Tonight, we raid the nether for gold and glory!"*'
    assert clean_reply(raw) == "Tonight, we raid the nether for gold and glory!"


def test_clean_reply_keeps_emphasis_after_a_comma():
    raw = "Sam: oh, *chicken jockeys* are my dream team!"
    assert clean_reply(raw) == "Sam, oh, chicken jockeys are my dream team!"


def test_clean_reply_uses_next_paragraph_when_first_is_only_an_action():
    assert clean_reply("*waves both arms wildly*\n\nHey Alex, over here!") == "Hey Alex, over here!"


def test_clean_reply_still_drops_long_actions_mid_sentence():
    raw = "Sam: *dramatically slams virtual fist on table* the *ENDERMAN*, obviously!"
    assert clean_reply(raw) == "Sam, the ENDERMAN, obviously!"



def test_clean_reply_keeps_only_quoted_speech_from_narration():
    raw = ('Steve claps and does a little jig as you reappear right next to Testsam, grinning. '
           '"Ooooh, we’re together at last! What’s the plan, my young hero?"')
    assert clean_reply(raw) == "Ooooh, we’re together at last! What’s the plan, my young hero?"


def test_clean_reply_drops_third_person_narration_sentences():
    assert clean_reply("Steve jumps up and down. On my way, Alex!") == "On my way, Alex!"
    assert clean_reply("Steve is here and ready!") == "Steve is here and ready!"



def test_clean_reply_keeps_parentheses_that_carry_numbers():
    assert clean_reply("A cherry grove is just (1199 blocks north-east) away!") == "A cherry grove is just (1199 blocks north-east) away!"
    assert clean_reply("On my way (don't tell the creepers)!") == "On my way!"



def test_clean_reply_drops_bare_stage_directions_between_sentences():
    raw = "Ooooh, cherries?! Waves arms dramatically A whole grove of them? 1065 blocks north!"
    assert clean_reply(raw) == "Ooooh, cherries?! A whole grove of them? 1065 blocks north!"
    raw = "Dang, a mineshaft? Clutches imaginary hat That’s just 198 blocks south!"
    assert clean_reply(raw) == "Dang, a mineshaft? That’s just 198 blocks south!"


def test_clean_reply_keeps_normal_sentences_that_start_with_s_words():
    for ok in ["Diamonds are rare. Iron is common!", "Wow! Creepers explode, Sam. Run!", "Yes! Alex wins this round."]:
        assert clean_reply(ok) == ok



def test_clean_reply_drops_past_tense_narration_even_without_full_stop():
    assert clean_reply("Steve looked around") == ""  # real reply to "are there any mobs nearby?"
    assert clean_reply("Steve looked around. Two zombies, Alex!") == "Two zombies, Alex!"



def test_clean_reply_cuts_echoed_notes():
    raw = ("Not unless I get a bed first... Or a really shiny diamond pillow. "
           "(Notes for your reply: my bed is in my cave at Y 47, about 150 blocks north-west of here.")
    assert clean_reply(raw) == "Not unless I get a bed first... Or a really shiny diamond pillow."


def test_made_up_coordinates_are_dropped():
    from brain.chat import drop_made_up_coords
    reply = "West, straight as a diamond sword! Keep going, village's at -1475, 66, 686 (about 500 blocks ahead)."
    assert drop_made_up_coords(reply, "Alex is in the Overworld at x=-1974, y=66, z=686") == "West, straight as a diamond sword!"
    real = "You're at -1974, 66, 686. Nice spot!"
    assert drop_made_up_coords(real, "Alex is in the Overworld at x=-1974, y=66, z=686") == real
    assert drop_made_up_coords("Count 1, 2, 3 and jump!", "") == "Count 1, 2, 3 and jump!"


def test_pointing_at_takes_the_first_compass_direction():
    from brain.chat import pointing_at
    assert pointing_at("Looked up: nearest village: about 300 blocks south-west of Alex.") == "south-west"
    assert pointing_at("Your body: follow done. Looked up: Sam is 12 blocks north of you.") == "north"
    assert pointing_at("Looked up: diamond: Deep underground, Y -64 to 16.") is None
    assert pointing_at("the northern lights are 5 blockschain east") is None


def test_stage_directions_become_gestures():
    from brain.chat import gesture_in
    assert gesture_in("*waves enthusiastically* Hey Sam! Ready for adventure?") == "wave"
    assert gesture_in("You did it! (jumps up and down) Woohoo!") == "celebrate"
    assert gesture_in("Sure thing. Steve nods wisely. Let's go!") == "nod"
    assert gesture_in("Hmm, *scratches head* I'd have to check.") == "hmm"
    assert gesture_in("[points toward the hills] The village is that way!") == "point"
    assert gesture_in("*bows* At your service. *jumps*") == "nod"  # the first one wins


def test_emphasis_and_plain_words_are_not_gestures():
    from brain.chat import gesture_in
    assert gesture_in("Let's *jump* in the river!") is None
    assert gesture_in("Cheers, Alex! The village is 300 blocks north.") is None
    assert gesture_in("(1199 blocks north-east)") is None
    assert gesture_in("*so* excited about this *spruce boat*") is None
