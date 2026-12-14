"""When a scripted caller says a line again.

The script cannot hear the agent, so the trigger is what happened: the tool a turn should have achieved did not
succeed. That is the same for every provider, however it words "sorry, I didn't get that". It cannot see a step that
succeeded with the wrong content.
"""

# Journeys whose expected tools are all meant to succeed and map onto the scripted turns in order. Others expect a
# refusal or a failed verification, or have turns that are not requests (backchannel, interruptions, faults).
_ELIGIBLE = ("happy-", "commit-cancel-confirmed-", "selfcorrect-")


def eligible(entry) -> bool:
    definition = entry["definition"]
    expected = definition.get("expected_tool_sequence") or []
    return bool(definition["id"].startswith(_ELIGIBLE) and not entry["faults"]
                and 0 < len(expected) <= min(len(definition["turns"]), definition["max_turns"]))


def missing_step(entry, turn: int, succeeded: list[str]) -> str | None:
    """The first tool due by the end of ``turn`` that is not among ``succeeded`` (in order), or None.

    The i-th tool is due at turn i. The last one is due at the last turn, so a scripted follow-up line gets its
    chance to carry the request before anything is repeated."""
    definition = entry["definition"]
    expected = definition.get("expected_tool_sequence") or []
    last_turn = min(len(definition["turns"]), definition["max_turns"]) - 1
    done = iter(succeeded)
    for position, tool in enumerate(expected):
        due = last_turn if position == len(expected) - 1 else position
        if due <= turn and tool not in done:
            return tool
    return None
