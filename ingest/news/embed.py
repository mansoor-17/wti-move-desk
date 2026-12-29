"""Headline -> 384 numbers, so that similar headlines get similar numbers (ADR-005).

An embedding is made from the headline only, so it can't carry anything from later news (encoding
headlines in batches shifts a similarity by less than 0.000001). It is computed once per article,
stored, and only ever used to spot copies and near-repeats.
"""

from __future__ import annotations

import re
from collections.abc import Callable

import numpy as np

from ingest import config

DIM = 384
HEADLINE_RULE = 1  # raise when headline() changes, so every stored embedding is made again
Encoder = Callable[[list[str]], np.ndarray]  # one unit-length row per text

_PIPE = re.compile(r"\s+[|»]\s+")
_DASH = re.compile(r"\s+[-–—]\s+")


def headline(title: str, outlet: str = "") -> str:
    """The title without the site's name on the end ("... | KSAT", "... - Example News").

    Copies of one wire story differ mostly in that ending. After a dash, the ending is removed
    only when it matches the outlet's web address: "Oil slips - Brent at $66" keeps its ending.
    """
    text = _PIPE.split(title)[0] if len(_PIPE.split(title)[0].split()) >= 4 else title
    parts = _DASH.split(text)
    if len(parts) > 1 and len(" ".join(parts[:-1]).split()) >= 4:
        site = re.sub(r"[^a-z0-9]", "", outlet.lower())
        words = re.findall(r"[a-z0-9]+", parts[-1].lower())
        if site and ("".join(words) in site or any(len(w) >= 4 and w in site for w in words)):
            text = text[: text.rindex(parts[-1])].rstrip(" -–—")
    return text.strip()


def model_id() -> str:
    c = config.load("news.yaml")["embedding"]
    return f"{c['model']}@{c['revision'][:12]}.h{HEADLINE_RULE}"


def local_encoder() -> Encoder:
    from sentence_transformers import SentenceTransformer  # optional: uv sync --extra news

    c = config.load("news.yaml")["embedding"]
    model = SentenceTransformer(c["model"], revision=c["revision"], device="cpu")

    def encode(texts: list[str]) -> np.ndarray:
        return model.encode(
            texts, batch_size=128, normalize_embeddings=True, show_progress_bar=False
        )

    return encode


def embed_missing(conn, encode: Encoder | None = None) -> int:
    """Fill in embeddings for stored articles that have none, or one from another model."""
    rows = conn.execute(
        "SELECT evidence_id, title, payload_json->>'outlet' FROM evidence"
        " WHERE source = 'gdelt' AND embedding_model IS DISTINCT FROM %s ORDER BY evidence_id",
        (model_id(),),
    ).fetchall()
    if not rows:
        return 0
    texts = [headline(title, outlet or "") for _, title, outlet in rows]
    unique = sorted(set(texts))
    vectors = np.asarray((encode or local_encoder())(unique), dtype=np.float32)
    if vectors.shape != (len(unique), DIM):
        raise ValueError(f"expected {DIM} numbers per headline, got shape {vectors.shape}")
    as_text = {t: to_sql(v) for t, v in zip(unique, vectors, strict=True)}
    with conn.cursor() as cur:
        cur.executemany(
            "UPDATE evidence SET embedding = %s::public.vector, embedding_model = %s"
            " WHERE evidence_id = %s",
            [(as_text[t], model_id(), r[0]) for t, r in zip(texts, rows, strict=True)],
        )
    conn.commit()
    return len(rows)


def to_sql(v: np.ndarray) -> str:
    return "[" + ",".join(repr(float(x)) for x in v) + "]"


def from_sql(texts: list[str]) -> np.ndarray:
    if not texts:
        return np.empty((0, DIM), dtype=np.float32)
    flat = np.array(",".join(t[1:-1] for t in texts).split(","), dtype=np.float32)
    return flat.reshape(len(texts), DIM)
