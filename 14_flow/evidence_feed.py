"""Local operator-curated evidence summaries. Never grant approval or read referenced paths."""
import json
import re


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate field")
    return data


def _valid_claim(row):
    return (type(row) is dict and set(row) == {"scope", "text", "source", "checks"}
            and row["scope"] == "开发集"
            and all(type(row[k]) is str and 0 < len(row[k].strip()) <= 512 for k in ("text", "source"))
            and type(row["checks"]) is list and 0 < len(row["checks"]) <= 100
            and all(type(s) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", s)
                    for s in row["checks"]))


def read(root):
    path = root / "runtime" / "evidence.json"
    empty = dict(claims=[], recoveries=[])
    try:
        if path.parent.is_symlink() or path.is_symlink():
            raise ValueError("symlink")
        if not path.exists():
            return empty
        if not path.is_file():
            raise ValueError("invalid file")
        with path.open("rb") as stream:
            raw = stream.read(262145)
        if len(raw) > 262144:
            raise ValueError("oversize")
        data = json.loads(raw, object_pairs_hook=_unique, parse_constant=lambda _: None)
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        claims, recoveries = data.get("claims", []), data.get("recoveries", [])
        if not (type(claims) is list and type(recoveries) is list and
                all(_valid_claim(c) for c in claims) and all(type(r) is dict for r in recoveries)):
            raise ValueError("invalid evidence")
        return dict(claims=claims, recoveries=recoveries)
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return dict(empty, unavailable=True)
