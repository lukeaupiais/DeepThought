"""Tells the live map what the agent is doing.

The app runs this for each step of the agent, with the step as JSON on its
input. It passes the step on to the map of the same chat, served on this
computer by ``deepthought-mcp``, and to nothing else. It never holds a step up
and never fails one: with no map to tell, it ends quietly.

``--note`` asks the map instead whether the agent should show it to the person,
and prints that for the agent.
"""

import http.client
import json
import sys
import time
from pathlib import Path

CARDS = Path.home() / ".cache" / "deepthought" / "panes"
# A chat's first message can come before its map is there.
WAIT_FOR_MAP = 20
LONGEST_TEXT = 100_000


def maps(cwd):
    """The maps of the folder a step was taken in: the nearest folder first."""
    found = []
    for path in CARDS.glob("*.json"):
        try:
            card = json.loads(path.read_text())
            space, here = Path(card["workspace"] or "/"), Path(cwd or "/")
            port, key = card["port"], card["key"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if space == here or space in here.parents or here in space.parents:
            inside = here == space or space in here.parents
            found.append((not inside, -len(space.parts), port, key))
    return [{"port": port, "key": key} for _, _, port, key in sorted(found)]


def tell(card, path, body):
    link = http.client.HTTPConnection("127.0.0.1", card["port"], timeout=3)
    try:
        link.request(
            "POST",
            path,
            json.dumps(body),
            {"Content-Type": "application/json", "X-DeepThought-Key": card["key"]},
        )
        answer = link.getresponse()
        return json.loads(answer.read()) if answer.status == 200 else {}
    except (OSError, ValueError, http.client.HTTPException):
        return {}
    finally:
        link.close()


def short(value):
    """The event without the bulk of long texts: the map keeps names only."""
    if isinstance(value, str):
        return value[:LONGEST_TEXT]
    if isinstance(value, list):
        return [short(v) for v in value[:2000]]
    if isinstance(value, dict):
        return {k: short(v) for k, v in value.items()}
    return value


def pass_on(event):
    """Give the event to its chat's map; says whether one took it."""
    cards = maps(event.get("cwd"))
    # The map that has the chat, else the first that will have it.
    return any(
        tell(card, "/api/pane/event", {"event": event, "claim": claim}).get("taken")
        for claim in (False, True)
        for card in cards
    )


def main():
    event = short(json.load(sys.stdin))
    if "--note" in sys.argv:
        for card in maps(event.get("cwd")):
            answer = tell(card, "/api/pane/note", {"session_id": event["session_id"]})
            if "note" not in answer:
                continue
            if answer["note"]:
                said = {
                    "hookEventName": event["hook_event_name"],
                    "additionalContext": answer["note"],
                }
                print(json.dumps({"hookSpecificOutput": said}))
            return
        return
    until = time.monotonic() + WAIT_FOR_MAP
    while not pass_on(event):
        if event["hook_event_name"] != "UserPromptSubmit" or time.monotonic() > until:
            return
        time.sleep(0.5)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - the agent's work goes on without the map
        pass
    sys.exit(0)
