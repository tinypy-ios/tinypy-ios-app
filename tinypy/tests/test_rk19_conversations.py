"""Protect the conversation split and prevent full-sentence dictionary shortcuts."""

import csv
import hashlib
import re
from pathlib import Path

DATA = Path(__file__).with_name("data")
FROZEN = {
    "tune": "119cd250b01f567275c11aebdf429bc53b08a82daf460ee0a92153c8f5e91191",
    "holdout": "6837ff6162c0e50a12e7b6818ddfede3c07bb16c7ddadd52e96559c858980b7c",
}


def rows(name):
    with (DATA / f"grammar-{name}.tsv").open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def test_frozen_conversation_splits():
    old = ("daily", "confirmation", "heldout", "heldout-r14")
    inputs = {row["pinyin"] for name in old for row in rows(name)}
    sentences = {row["expected"] for name in old for row in rows(name)}
    for split, digest in FROZEN.items():
        name = f"rk19-{split}"
        data = (DATA / f"grammar-{name}.tsv").read_text(encoding="utf-8")
        assert hashlib.sha256(data.encode()).hexdigest() == digest
        corpus = rows(name)
        assert len(corpus) == 60
        assert {row["category"] for row in corpus} == {
            "plans",
            "food",
            "shopping",
            "family",
            "dates",
            "money",
            "work",
        }
        for row in corpus:
            assert row["source"] == name
            assert re.fullmatch("[a-z]+", row["pinyin"])
            assert row["pinyin"] not in inputs
            assert row["expected"] not in sentences
            inputs.add(row["pinyin"])
            sentences.add(row["expected"])

    path = DATA.parents[1] / "rime-config/data/tinypy_everyday.dict.yaml"
    words = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if "\t" in line and not line.startswith("#"):
            word, syllables, weight = line.split("\t")
            assert word not in words and word not in sentences
            assert len(word) == len(syllables.split())
            assert int(weight) > 0
            words.add(word)
