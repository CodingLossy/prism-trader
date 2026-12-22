"""Section revisions for authenticated phone refreshes. No per-device server cache."""
from hashlib import blake2b
import json
import re

# Account-specific quotes and paper records are always refreshed, including removals.
SECTIONS = ("daily", "watch", "research", "coverage", "study", "paper_curves", "close_briefs")
CURSOR = re.compile(r"v1(?:\.[0-9a-f]{32}){7}")


def transfer(data, header, session, key):
    if header != "v1" and not CURSOR.fullmatch(header):
        return data
    previous = header.split(".")[1:]
    payload = data.copy()
    reused = []
    versions = []
    for i, name in enumerate(SECTIONS):
        tag = blake2b(key=key, digest_size=16)
        tag.update(session)
        tag.update(b"\0" + name.encode() + b"\0")
        if name in data:
            tag.update(json.dumps(data[name], ensure_ascii=False, allow_nan=False,
                                  separators=(",", ":"), sort_keys=True).encode())
        versions.append(tag.hexdigest())
        if previous and previous[i] == versions[i] and name in payload:
            reused.append(name)
            del payload[name]
    return dict(schema="prism.sync.v1", base=header, cursor="v1." + ".".join(versions),
                reuse=reused, data=payload)
