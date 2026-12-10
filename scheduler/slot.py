"""Coalesce native and external news triggers in the same 45-minute UTC slot."""
import os
import sys
import time
from pathlib import Path

PERIOD = 45
OFFSETS = {"tvinpick/science-channel": 25, "supporttunesense-tech/animal-facts": 2}
WEATHER = {"30 4 * * *", "30 5 * * *"}
STATE = Path("state/news_schedule_slot.txt")


def decision(event, cron, supplied, repo, now, previous):
    if event == "schedule" and cron in WEATHER:
        return True, ""
    if event != "schedule" and not (event == "workflow_dispatch" and supplied):
        return True, ""
    offset = OFFSETS[repo]
    current = now - (now - offset) % PERIOD
    if supplied:
        # A delayed dispatch may rescue one uncompleted previous slot.
        # Record the CURRENT slot, so a queued native or external invocation
        # cannot repeat the same editorial pass.
        if not supplied.isascii() or not supplied.isdecimal() or len(supplied) > 12:
            return False, ""
        requested = int(supplied)
        if (str(requested) != supplied or requested % PERIOD != offset
                or requested > current or requested < current - PERIOD
                or requested <= previous):
            return False, ""
    return current > previous, str(current)


if __name__ == "__main__":
    if sys.argv[1] == "record":
        STATE.write_text(str(int(os.environ["SLOT"])) + "\n")
    else:
        env = os.environ
        now = int(time.time() // 60)
        previous = int(STATE.read_text()) if STATE.exists() else -1
        event = env["GITHUB_EVENT_NAME"]
        supplied = env.get("REQUESTED_SLOT", "")
        run, slot = decision(event, env.get("CRON", ""), supplied,
                             env["GITHUB_REPOSITORY"], now, previous)
        requested = supplied if supplied.isascii() and supplied.isdecimal() and len(supplied) <= 12 else ("invalid" if supplied else "none")
        lag = now - int(requested) if requested.isdecimal() else "n/a"
        trigger = "external" if event == "workflow_dispatch" and supplied else event
        print(f"News timer: run={run}, slot={slot or 'ordinary invocation'}")
        print(f"Timer trace: trigger={trigger}, requested={requested}, actual_minute={now}, previous={previous}, lag_min={lag}")
        with open(env["GITHUB_OUTPUT"], "a") as out:
            print("run=" + str(run).lower(), "slot=" + slot, sep="\n", file=out)
