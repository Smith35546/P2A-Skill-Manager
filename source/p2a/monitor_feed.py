"""Read an opt-in Context Monitor projection, without reading Codex rollouts."""
import hashlib
import json
import re

from p2a.monitor_history import ingest


def _mark(stream, position):
    size = min(position, 512)
    stream.seek(position - size)
    return hashlib.sha256(stream.read(size)).hexdigest()


def poll(path, db, stream_id, origin):
    def batch(prior, checkpoint):
        with path.open("rb") as stream:
            raw = stream.readline(257)
            if not raw.endswith(b"\n") or len(raw) > 256:
                raise ValueError("Monitoring feed header unavailable")
            header = json.loads(raw)
            if not isinstance(header, dict) or header.get("type") != "p2a_feed" or header.get("version") != 1:
                raise ValueError("Expected a Context Monitor projection")
            generation = header.get("generation")
            if not isinstance(generation, str) or not re.fullmatch(r"[0-9a-f]{32}", generation):
                raise ValueError("Invalid feed generation")
            position = stream.tell()
            if prior:
                if prior["generation"] != generation:
                    raise ValueError("Feed changed; select a new alias")
                position = prior["offset"]
                stream.seek(0, 2)
                if stream.tell() < position or _mark(stream, position) != prior["boundary"]:
                    raise ValueError("Feed truncated or replaced; select a new alias")
            stream.seek(position)
            for _ in range(10000):
                raw = stream.readline(4097)
                if not raw or not raw.endswith(b"\n"):
                    if len(raw) > 4096:
                        raise ValueError("Unexpected oversized feed record")
                    break
                position = stream.tell()
                try:
                    item = json.loads(raw)
                except (ValueError, RecursionError):
                    item = None
                yield item
            checkpoint.update(generation=generation, offset=position, boundary=_mark(stream, position))
    return ingest(db, stream_id, origin, None, feed_reader=batch)
