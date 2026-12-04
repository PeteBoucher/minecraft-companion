import asyncio
from types import SimpleNamespace as NS

from brain.config import Config
from brain.llm import Llm


def _call(name, arguments):
    return NS(id="c1", function=NS(name=name, arguments=arguments))


def _response(content=None, tool_calls=None, finish_reason="stop"):
    return NS(choices=[NS(message=NS(content=content, tool_calls=tool_calls), finish_reason=finish_reason)])


class ScriptedClient:
    """Stands in for AsyncOpenAI, returning queued responses and recording requests."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []
        self.chat = NS(completions=NS(create=self._create))

    async def _create(self, **kwargs):
        self.requests.append(kwargs)
        return self.responses.pop(0)


def test_decide_returns_parsed_tool_calls_and_sends_only_the_line():
    client = ScriptedClient(_response(tool_calls=[_call("come_to", '{"player": "Sam"}')]))
    calls = asyncio.run(Llm(Config(), client).decide("Sam: steve come here", tools=[{"t": 1}]))
    assert calls == [("come_to", {"player": "Sam"})]
    request = client.requests[0]
    assert request["temperature"] == 0 and request["tools"] == [{"t": 1}]
    assert request["messages"][-1] == {"role": "user", "content": "Sam: steve come here"}


def test_decide_with_no_tool_calls_is_empty():
    client = ScriptedClient(_response(content="none"))
    assert asyncio.run(Llm(Config(), client).decide("Sam: hi steve", tools=[])) == []


def test_decide_tolerates_bad_arguments():
    client = ScriptedClient(_response(tool_calls=[_call("stay", "{not json"), _call("stay", "[1]")]))
    assert asyncio.run(Llm(Config(), client).decide("x", tools=[])) == [("stay", {}), ("stay", {})]


def test_reply_has_no_tools_and_trims_cut_off_text():
    client = ScriptedClient(_response(content="Sure thing! And another thing about cre", finish_reason="length"))
    assert asyncio.run(Llm(Config(), client).reply([{"role": "user", "content": "Sam: hi"}])) == "Sure thing!"
    assert "tools" not in client.requests[0]


def test_reply_attaches_this_turns_notes_to_the_last_message_only():
    client = ScriptedClient(_response(content="About 300 blocks west!"))
    history = [{"role": "user", "content": "Sam: steve where's a village"}]
    asyncio.run(Llm(Config(), client).reply(history, ["Looked up: nearest village: 300 blocks west of Sam."], "Sam"))
    sent = client.requests[0]["messages"]
    assert sent[-1]["content"].endswith("(Notes for your reply: Looked up: nearest village: 300 blocks west of Sam. Answer Sam now, using these notes.)")
    assert history[0]["content"] == "Sam: steve where's a village"  # caller's history untouched
