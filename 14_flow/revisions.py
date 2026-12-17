"""Import untrusted REG text and append a single draft per returned CW plan.

The existing Harness db lock serializes writes with review and submission.
The committed child file is also the replay receipt. No second index needs
repair after a crash. A feedback retry reuses its first REG snapshot.
"""
import os
import re
import time
import unicodedata


PLAN_ID = re.compile(r"P-[a-f0-9]{10}")
MAX_NOTES = 512
MAX_PER_PLAN = 20
MAX_CHARS = 500


def _require(ok, why):
    if not ok:
        raise ValueError(why)


def _identifier(i):
    _require(isinstance(i, str) and PLAN_ID.fullmatch(i), "Invalid CW plan ID")
    return i


def _text(value):
    _require(isinstance(value, str) and len(value) <= MAX_CHARS, "Invalid text length")
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    _require(not any(unicodedata.category(c) in ("Cc", "Cs") and c not in "\n\t"
                     or unicodedata.bidirectional(c) in
                     ("RLO", "LRO", "RLE", "LRE", "PDF", "LRI", "RLI", "FSI", "PDI")
                     for c in value), "Invalid control character")
    value = value.strip()
    _require(value, "Empty feedback or note")
    return value


def _commit(cw, path, value):
    # cw.save already fsyncs the temp file before replacing the destination.
    cw.save(path, value)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _notes_file(cw):
    directory = cw.D / "cwflow"
    path = directory / "notes.json"
    _require(not directory.is_symlink() and not path.is_symlink(), "Invalid notes path")
    return path


def _group(rows):
    _require(isinstance(rows, list) and len(rows) <= MAX_NOTES, "Invalid REG batch")
    groups = {}
    for row in rows:
        _require(isinstance(row, dict) and set(row) == {"id", "text"}, "Invalid REG note")
        key, text = _identifier(row["id"]), _text(row["text"])
        values = groups.setdefault(key, [])
        if text not in values:
            _require(len(values) < MAX_PER_PLAN, "Too many notes for plan")
            values.append(text)
    return groups


def read_notes(cw):
    """Read one atomic snapshot. No lock needed, even inside revise()."""
    path = _notes_file(cw)
    if not path.exists():
        return {}
    saved = cw.read_small(path)
    _require(all(isinstance(v, list) for v in saved.values()), "Invalid notes snapshot")
    return _group([{"id": i, "text": t} for i, texts in saved.items() for t in texts])


def receive(cw, notes):
    """Replace the complete notes snapshot. Unknown IDs cannot create plans."""
    groups = _group(notes)
    with cw.lock("db"):
        path = _notes_file(cw)
        path.parent.mkdir(exist_ok=True, mode=0o700)
        _require(not (cw.D / "plans").is_symlink(), "Invalid plans path")
        keep = {}
        for key, values in groups.items():
            src = cw.planfile(key)
            if src.is_file() and not src.is_symlink() and cw.load(src).get("id") == key:
                keep[key] = values
        # Keep the file readable by cw.read_small even with escaped Unicode.
        import json
        _require(len(json.dumps(keep, ensure_ascii=False).encode()) <= 1048576,
                 "REG snapshot exceeds 1 MiB")
        if not path.exists() or read_notes(cw) != keep:
            _commit(cw, path, keep)
        return keep


def _validate(cw, p, i):
    _require(isinstance(p, dict) and p.get("id") == i and isinstance(p.get("body"), dict),
             "Invalid CW plan")
    rev = cw.digest(p["body"])
    _require(p.get("revision") == rev and i == "P-" + rev[:10], "Plan version mismatch")


def _derive(parent, feedback, snapshot):
    # Replace all prior revision fields rather than nesting history or
    # appending to check/title. The parent chain retains the original texts.
    return dict(parent["body"], parent=parent["id"], parent_revision=parent["revision"],
                feedback=feedback, reg_notes=snapshot)


def revise(cw, i, revision, feedback):
    """A returned plan plus feedback yields a new unapproved immutable version."""
    i, feedback = _identifier(i), _text(feedback)
    with cw.lock("db"):
        src = cw.planfile(i)
        _require(not src.parent.is_symlink() and not src.is_symlink() and src.is_file(),
                 "Missing or invalid parent plan")
        parent = cw.load(src)
        _validate(cw, parent, i)
        _require(parent["state"] == "RETURNED" and parent["revision"] == revision,
                 "Requires this exact returned version")

        existing = None
        for path in src.parent.glob("*.json"):
            _require(not path.is_symlink(), "Invalid plan file")
            p = cw.load(path)
            if p.get("parent") != i and p.get("body", {}).get("parent") != i:
                continue
            _require(existing is None, "More than one child found")
            _validate(cw, p, path.stem)
            notes = p["body"].get("reg_notes")
            _require(isinstance(notes, list) and p.get("parent") == i and
                     p.get("feedback") == feedback and
                     p["body"] == _derive(parent, feedback, notes),
                     "A different revision already exists for this parent")
            existing = p
        if existing is not None:
            return existing

        body = _derive(parent, feedback, read_notes(cw).get(i, []))
        rev = cw.digest(body)
        child_id = "P-" + rev[:10]
        dst = cw.planfile(child_id)
        _require(not dst.exists() and not dst.is_symlink(), "CW plan ID collision")
        child = dict(id=child_id, revision=rev, body=body, state="PENDING",
                     created=time.time(), parent=i, feedback=feedback)
        _commit(cw, dst, child)
        cw.log("revision", id=child_id, parent=i, revision=rev)
        return child
