import asyncio

from brain.wiki import Wiki, summarize

PAGE = """A sniffer is an ancient passive mob that digs up seeds. It hatches from sniffer eggs.
== Behavior ==
Sniffers sniff the air and dig in dirt, grass and moss blocks for torchflower seeds.
In Bedrock Edition, sniffers can dig on mud as well.
Sniffers were added in Java Edition 1.20 after winning the mob vote.
Sniffer eggs hatch faster when placed on moss blocks.
== Trivia ==
The sniffer's nose is the largest of any mob in the game, which makes it very good at smelling."""


class FakeWiki:
    def __init__(self, hits):
        self.hits, self.calls = hits, []

    async def __call__(self, params):
        self.calls.append(params)
        if params.get("list") == "search":
            return {"query": {"search": [{"title": t} for t in self.hits]}}
        return {"query": {"pages": {"1": {"title": params["titles"], "extract": PAGE}}}}


def test_summary_keeps_the_intro_and_matching_sentences_but_no_other_editions_or_history():
    text = summarize(PAGE, "sniffer eggs hatch")
    assert text.startswith("A sniffer is an ancient passive mob that digs up seeds. It hatches from sniffer eggs.")
    assert "hatch faster when placed on moss" in text
    assert "Bedrock" not in text and "were added" not in text


def test_skips_changelog_pages_and_caches_answers(tmp_path):
    fetch = FakeWiki(["Java Edition 1.20", "Sniffer"])
    wiki = Wiki(fetch, tmp_path / "cache.json")
    title, summary = asyncio.run(wiki.look_up("sniffer"))
    assert title == "Sniffer" and summary.startswith("A sniffer is")
    assert asyncio.run(Wiki(fetch, tmp_path / "cache.json").look_up("Sniffers")) == (title, summary)  # from disk
    assert len(fetch.calls) == 2  # one search, one page
    assert fetch.calls[0]["srsearch"] == "sniffer"  # only the topic goes out


def test_nothing_found():
    assert asyncio.run(Wiki(FakeWiki([]), None).look_up("unicorn")) is None
    assert asyncio.run(Wiki(FakeWiki([]), None).look_up("how do you")) is None
