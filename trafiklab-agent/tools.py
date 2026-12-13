"""What the model sees (TOOLS) and how its requests are carried out (run_tool)."""
import json

import trafiklab

STOP_ID = {"type": "string", "description": "Stop id returned by find_stop"}
BOARD_PROPERTIES = {
    "stop_id": STOP_ID,
    "transport_mode": {"type": "string", "enum": sorted(trafiklab.TRANSPORT_MODES),
                       "description": "Omit to get every mode"},
    "canceled_only": {"type": "boolean", "description": "Only canceled services"},
}

TOOLS = [
    {
        "name": "find_stop",
        "description": "Search Swedish public transport stops by name. Call this first to get stop ids.",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "Place or stop name"}},
            "required": ["name"],
        },
    },
    {
        "name": "plan_trip",
        "description": "Journeys from one stop to another, with arrival times and changes. "
                       "Use for 'how do I get from A to B'.",
        "input_schema": {
            "type": "object",
            "properties": {
                "origin_id": STOP_ID,
                "destination_id": STOP_ID,
                "time": {"type": "string", "description": "HH:MM, 24-hour. Omit for now."},
                "date": {"type": "string", "description": "YYYY-MM-DD. Omit for today."},
            },
            "required": ["origin_id", "destination_id"],
        },
    },
    {
        "name": "get_departures",
        "description": "Live departures from one stop in the next 60 minutes, with delays and cancellations.",
        "input_schema": {"type": "object", "properties": BOARD_PROPERTIES, "required": ["stop_id"]},
    },
    {
        "name": "get_arrivals",
        "description": "Live arrivals at one stop in the next 60 minutes, with delays and cancellations.",
        "input_schema": {"type": "object", "properties": BOARD_PROPERTIES, "required": ["stop_id"]},
    },
]

FUNCTIONS = {
    "find_stop": trafiklab.find_stop,
    "plan_trip": trafiklab.plan_trip,
    "get_departures": trafiklab.get_departures,
    "get_arrivals": trafiklab.get_arrivals,
}


SCHEMAS = {tool["name"]: tool["input_schema"] for tool in TOOLS}


def check_arguments(schema: dict, arguments: dict) -> dict:
    """Check the model's arguments against the tool's schema, fixing harmless type slips.

    Raises ValueError with a message that tells the model what to change.
    """
    if not isinstance(arguments, dict):
        raise ValueError("arguments must be an object")
    # Models often send null or "" for an optional argument they mean to leave out.
    given = {key: value for key, value in arguments.items() if value not in (None, "")}
    properties = schema["properties"]
    unknown = sorted(set(given) - set(properties))
    if unknown:
        raise ValueError(f"unknown arguments: {', '.join(unknown)}")
    missing = [key for key in schema.get("required", []) if key not in given]
    if missing:
        raise ValueError(f"missing arguments: {', '.join(missing)}")

    checked = {}
    for key, value in given.items():
        rule = properties[key]
        if rule["type"] == "boolean":
            # The string "false" is truthy in Python, so convert it explicitly.
            if isinstance(value, str) and value.lower() in ("true", "false"):
                value = value.lower() == "true"
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be true or false")
        elif rule["type"] == "string":
            if type(value) is int:
                value = str(value)
            if not isinstance(value, str):
                raise ValueError(f"{key} must be a string")
            if "enum" in rule:
                value = value.upper()
                if value not in rule["enum"]:
                    raise ValueError(f"{key} must be one of {', '.join(rule['enum'])}")
        else:
            raise NotImplementedError(f"No check for type {rule['type']}")
        checked[key] = value
    return checked


def run_tool(name: str, arguments: dict) -> tuple[str, bool]:
    """Run one tool call. Returns (text for the model, whether it is an error)."""
    if name not in FUNCTIONS:
        return f"Unknown tool: {name}", True
    try:
        arguments = check_arguments(SCHEMAS[name], arguments)
    except ValueError as error:
        return f"Invalid arguments for {name}: {error}", True
    # Anything else raised here is a bug in our code, so let it crash with a traceback.
    try:
        result = FUNCTIONS[name](**arguments)
    except trafiklab.TrafiklabError as error:
        return str(error), True
    return json.dumps(result, ensure_ascii=False) if result else "No results.", False
