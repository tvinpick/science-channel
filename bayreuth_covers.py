"""Approved Bayreuth 24 artwork, stored as repository-local PNG files."""
from pathlib import Path

from bayreuth_news import CITY_PLACES

ROOT = Path(__file__).resolve().parent
COVERS = {
    "city": "file_000000005db08210bd4b1af8f97c96b5.png",
    "urgent": "file_0000000016c48210813544ccc4137b0e.png",
    "police": "file_00000000dba88210b06948678b24601b.png",
    "incidents": "file_00000000f8e88210a505cd445bc7e8ee.png",
    "roads": "file_0000000048048210a79d785232bc5ac2.png",
    "transport": "file_00000000732c8210abf846b1ac7eb846.png",
    "district": "file_00000000cf808210ab4c133b7308a1aa.png",
    "events": "file_00000000c194821082e45152ff0276c3.png",
    "weather": "file_000000006da88210980483f3547cb96d.png",
    "important": "file_000000009ad48210924354dbfef4303d.png"
}
TOPICS = {"roads": "roads", "transport": "transport", "police": "police",
          "fire": "incidents", "events": "events", "weather": "weather",
          "community": "district", "utilities": "important", "schools": "important",
          "health": "important", "waste": "important", "city": "city"}


def cover_for(post):
    if post.get("importance") == "urgent":
        return "cover:urgent"
    category = TOPICS.get(post.get("topic"), "city")
    if category == "city" and post.get("place") not in CITY_PLACES:
        category = "district"
    return "cover:" + category


def cover_path(image):
    if not isinstance(image, str) or not image.startswith("cover:"):
        return None
    filename = COVERS.get(image[6:])
    return ROOT / filename if filename else None
