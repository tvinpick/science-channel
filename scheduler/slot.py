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
    if supplied and supplied != str(current):
        return False, ""
    return current > previous, str(current)


if __name__ == "__main__":
    if sys.argv[1] == "record":
        STATE.write_text(str(int(os.environ["SLOT"])) + "\n")
    else:
        env = os.environ
        run, slot = decision(env["GITHUB_EVENT_NAME"], env.get("CRON", ""), env.get("REQUESTED_SLOT", ""),
                             env["GITHUB_REPOSITORY"], int(time.time() // 60),
                             int(STATE.read_text()) if STATE.exists() else -1)
        print(f"News timer: run={run}, slot={slot or 'ordinary invocation'}")
        with open(env["GITHUB_OUTPUT"], "a") as out:
            print("run=" + str(run).lower(), "slot=" + slot, sep="\n", file=out)
