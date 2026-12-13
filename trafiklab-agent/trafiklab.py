"""Small Trafiklab client, shaped for use as LLM tools.

Each function returns only the few fields a model needs, never the raw response.
"""
import contextlib
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = "https://realtime-api.trafiklab.se/v1"
RESROBOT_URL = "https://api.resrobot.se/v2.1"
TRANSPORT_MODES = {"BUS", "TRAIN", "TRAM", "METRO", "BOAT"}


class TrafiklabError(Exception):
    """An error whose message is safe to show to the model (no URL, no key)."""


def _api_key(env_name: str) -> str:
    """Each Trafiklab API has its own key, read from an environment variable."""
    key = os.environ.get(env_name, "").strip()
    if not key:
        raise TrafiklabError(f"Set the {env_name} environment variable (see README.md)")
    return key


def _fetch(url: str, params: dict) -> dict:
    try:
        with urllib.request.urlopen(f"{url}?{urllib.parse.urlencode(params)}", timeout=30) as response:
            return json.load(response)
    # "from None" hides the original exception, which can contain the URL and key.
    except urllib.error.HTTPError as error:
        raise TrafiklabError(f"Trafiklab request failed with HTTP {error.code}") from None
    except (OSError, ValueError):
        raise TrafiklabError("Could not get a valid response from Trafiklab") from None


def _get(path: str) -> dict:
    return _fetch(f"{BASE_URL}{path}", {"key": _api_key("TRAFIKLAB_KEY")})


@contextlib.contextmanager
def _parsing():
    """Turn a response with an unexpected shape into an error the model can read."""
    try:
        yield
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        # The model gets a short message; the traceback goes to stderr for us.
        logging.getLogger(__name__).exception("Could not parse the Trafiklab response")
        raise TrafiklabError("Unexpected response from Trafiklab") from None


def find_stop(name: str, limit: int = 5) -> list[dict]:
    """Search for stops by name. Returns the busiest matches first."""
    if not name.strip():
        raise TrafiklabError("name must not be empty")
    data = _get(f"/stops/name/{urllib.parse.quote(name.strip(), safe='')}")
    with _parsing():
        return [
            {"id": g["id"], "name": g["name"], "modes": g.get("transport_modes", [])}
            for g in data.get("stop_groups", [])[:limit]
        ]


def get_departures(stop_id: str, transport_mode: str | None = None, limit: int = 5,
                   canceled_only: bool = False) -> list[dict]:
    """Departures from a stop within the coming 60 minutes, including canceled ones."""
    return _board("departures", stop_id, transport_mode, limit, canceled_only)


def get_arrivals(stop_id: str, transport_mode: str | None = None, limit: int = 5,
                 canceled_only: bool = False) -> list[dict]:
    """Arrivals at a stop within the coming 60 minutes, including canceled ones."""
    return _board("arrivals", stop_id, transport_mode, limit, canceled_only)


def _board(kind: str, stop_id: str, transport_mode: str | None, limit: int,
           canceled_only: bool) -> list[dict]:
    # The arguments come from a model, so check them before they reach a URL.
    stop_id = str(stop_id)
    if not stop_id.isdigit():
        raise TrafiklabError("stop_id must be a numeric id returned by find_stop")
    mode = transport_mode.upper() if transport_mode else None
    if mode and mode not in TRANSPORT_MODES:
        raise TrafiklabError(f"transport_mode must be one of {sorted(TRANSPORT_MODES)}")
    limit = max(1, min(int(limit), 10))

    data = _get(f"/{kind}/{stop_id}")
    with _parsing():
        entries = data.get(kind, [])
        # Filter before cutting to "limit", or a late cancellation would be lost.
        if mode:
            entries = [e for e in entries if e["route"].get("transport_mode") == mode]
        if canceled_only:
            entries = [e for e in entries if e.get("canceled")]
        entries.sort(key=lambda e: e.get("realtime") or e["scheduled"])
        return [_summarize(kind, e) for e in entries[:limit]]


def _summarize(kind: str, entry: dict) -> dict:
    route = entry["route"]
    platform = entry.get("realtime_platform") or entry.get("scheduled_platform") or {}
    summary = {
        "time": (entry.get("realtime") or entry["scheduled"])[11:16],  # Swedish local time
        "delay_min": round((entry.get("delay") or 0) / 60),
        "line": route.get("designation"),
        "mode": route.get("transport_mode"),
    }
    if kind == "arrivals":
        summary["from"] = (route.get("origin") or {}).get("name")
    else:
        summary["to"] = route.get("direction") or (route.get("destination") or {}).get("name")
    summary["platform"] = platform.get("designation")
    summary["canceled"] = entry.get("canceled", False)
    # Alerts explain delays and cancellations. Added only when there are any.
    alerts = [a.get("text") or a.get("title") for a in entry.get("alerts") or []]
    if alerts:
        summary["alerts"] = [text.strip()[:200] for text in alerts[:2] if text]
    return summary


def plan_trip(origin_id: str, destination_id: str, time: str | None = None,
              date: str | None = None, limit: int = 3) -> list[dict]:
    """Journeys between two stops, leaving now or at the given Swedish date and time."""
    params = {"originId": str(origin_id), "destId": str(destination_id)}
    if not all(value.isdigit() for value in params.values()):
        raise TrafiklabError("origin_id and destination_id must be ids returned by find_stop")
    if time:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", time):
            raise TrafiklabError("time must be HH:MM, for example 17:30")
        params["time"] = time
    if date:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            raise TrafiklabError("date must be YYYY-MM-DD")
        params["date"] = date
    limit = max(1, min(int(limit), 5))
    params.update(format="json", passlist=0, numF=limit, numB=0,
                  accessId=_api_key("RESROBOT_KEY"))

    data = _fetch(f"{RESROBOT_URL}/trip", params)
    with _parsing():
        return [_summarize_trip(trip) for trip in data.get("Trip", [])[:limit]]


def _summarize_trip(trip: dict) -> dict:
    legs = []
    for leg in trip["LegList"]["Leg"]:
        start, stop = leg["Origin"], leg["Destination"]
        summary = {
            "from": start["name"],
            "departs": (start.get("rtTime") or start["time"])[:5],
            "to": stop["name"],
            "arrives": (stop.get("rtTime") or stop["time"])[:5],
        }
        if leg.get("type") == "JNY":
            summary["line"] = leg.get("name")
            summary["towards"] = leg.get("direction")
        else:
            summary["walk_meters"] = leg.get("dist")
        if leg.get("cancelled"):
            summary["canceled"] = True
        if leg.get("reachable") is False:
            summary["connection_at_risk"] = True
        legs.append(summary)
    rides = sum(leg.get("type") == "JNY" for leg in trip["LegList"]["Leg"])
    return {
        "date": trip["Origin"]["date"],
        "departs": legs[0]["departs"],
        "arrives": legs[-1]["arrives"],
        "duration_min": _minutes(trip["duration"]),
        "changes": max(rides - 1, 0),
        "legs": legs,
    }


def _minutes(duration: str) -> int:
    """Turn an ISO 8601 duration such as PT1H5M into minutes."""
    parts = dict((unit, int(n)) for n, unit in re.findall(r"(\d+)([DHM])", duration))
    return parts.get("D", 0) * 1440 + parts.get("H", 0) * 60 + parts.get("M", 0)


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 3 and sys.argv[1] == "trip":
        try:
            origin, destination = find_stop(sys.argv[2], 1), find_stop(sys.argv[3], 1)
            if not origin or not destination:
                sys.exit("Stop not found")
            when = sys.argv[4] if len(sys.argv) > 4 else None
            for trip in plan_trip(origin[0]["id"], destination[0]["id"], when):
                print(json.dumps(trip, ensure_ascii=False, indent=2))
        except TrafiklabError as error:
            sys.exit(str(error))
        sys.exit()

    place = sys.argv[1] if len(sys.argv) > 1 else "Uppsala"
    wanted = sys.argv[2] if len(sys.argv) > 2 else None
    try:
        stops = find_stop(place)
        print(*stops, sep="\n")
        if stops:
            stop = stops[0]
            for title, fetch in (("Departures from", get_departures), ("Arrivals at", get_arrivals)):
                print(f"\n{title} {stop['name']}:")
                print(*fetch(stop["id"], wanted) or ["none in the next 60 minutes"], sep="\n")
            canceled = get_departures(stop["id"], wanted, canceled_only=True)
            canceled += get_arrivals(stop["id"], wanted, canceled_only=True)
            print("\nCanceled:")
            print(*canceled or ["nothing canceled in the next 60 minutes"], sep="\n")
    except TrafiklabError as error:
        sys.exit(str(error))
