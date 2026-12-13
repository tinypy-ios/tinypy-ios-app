"""Replay first candidates from a precompiled TinyPY artifact on Windows.

Extract the 4301 CI rime-data artifact and pass its directory as --pack.
Pass --corpus for each TSV, in order, and point --out at a fresh directory.
Each arm has its own user directory. The original Wanxiang model is read
directly from the shared pack. Pass --new-pack to verify a rebuilt pack.
"""

from __future__ import annotations

import argparse
import csv
import ctypes as C
import os
import shutil
import subprocess
import sys
from hashlib import file_digest
from pathlib import Path

import yaml
from rime_engine_test import BELOW_NORMAL, Candidate, Context, Traits, init_size

SCHEMA = "rime_ice"
KEYS = (
    "collocation_max_length",
    "collocation_min_length",
    "collocation_penalty",
    "non_collocation_penalty",
    "weak_collocation_penalty",
    "rear_penalty",
)
POINT_3801 = (5, 2, -12, -12, -24, -18)
POINT_4301 = (5, 3, -16, -8, -100, -24)
POINT_4801 = (4, 3, -22, -12, -100, -40)
POINT_5201 = (5, 3, -18, -7, -100, -24)
CONFIG = Path(__file__).resolve().parents[1] / "rime-config/custom/rime_ice.custom.yaml"
ARMS = ("no_model", "3801", "4301", "new")
PAIRED_ARMS = ("no_model", "4301", "new")


class CandidateIterator(C.Structure):
    _fields_ = [("ptr", C.c_void_p), ("index", C.c_int), ("candidate", Candidate)]


def replay(
    dll: Path, pack: Path, user: Path, inputs: Path, output: Path, fast: bool
) -> None:
    with os.add_dll_directory(str(dll.parent)):
        rime = C.CDLL(str(dll))
    session_id = C.c_size_t
    for name, result, args in (
        ("Setup", None, (C.POINTER(Traits),)),
        ("Initialize", None, (C.POINTER(Traits),)),
        ("Finalize", None, ()),
        ("CreateSession", session_id, ()),
        ("DestroySession", C.c_int, (session_id,)),
        ("SelectSchema", C.c_int, (session_id, C.c_char_p)),
        ("ClearComposition", None, (session_id,)),
        ("SimulateKeySequence", C.c_int, (session_id, C.c_char_p)),
        ("GetContext", C.c_int, (session_id, C.POINTER(Context))),
        ("FreeContext", C.c_int, (C.POINTER(Context),)),
        ("CandidateListBegin", C.c_int, (session_id, C.POINTER(CandidateIterator))),
        ("CandidateListNext", C.c_int, (C.POINTER(CandidateIterator),)),
        ("CandidateListEnd", None, (C.POINTER(CandidateIterator),)),
    ):
        func = getattr(rime, f"Rime{name}")
        func.restype = result
        func.argtypes = args
    if fast:
        rime.RimeSetInput.argtypes = (session_id, C.c_char_p)
        rime.RimeSetInput.restype = C.c_int

    traits = Traits()
    init_size(traits)
    traits.shared_data_dir = os.fsencode(pack)
    traits.user_data_dir = os.fsencode(user)
    traits.log_dir = os.fsencode(user)
    traits.distribution_name = b"TinyPY grammar A/B"
    traits.distribution_code_name = b"tinypy-grammar-ab"
    traits.distribution_version = b"1"
    traits.app_name = b"rime.tinypy-grammar-ab"
    traits.min_log_level = 0
    kernel = C.windll.kernel32
    kernel.GetCurrentProcess.restype = C.c_void_p
    kernel.SetPriorityClass.argtypes = (C.c_void_p, C.c_ulong)
    kernel.SetPriorityClass(kernel.GetCurrentProcess(), BELOW_NORMAL)
    rime.RimeSetup(C.byref(traits))
    rime.RimeInitialize(C.byref(traits))
    session = rime.RimeCreateSession()
    try:
        if not session or not rime.RimeSelectSchema(session, SCHEMA.encode()):
            raise RuntimeError("librime failed to open the precompiled schema")
        with output.open("w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file, delimiter="\t", lineterminator="\n")
            for pinyin in inputs.read_text(encoding="ascii").splitlines():
                rime.RimeClearComposition(session)
                send = rime.RimeSetInput if fast else rime.RimeSimulateKeySequence
                if not send(session, pinyin.encode("ascii")):
                    raise RuntimeError(f"librime rejected {pinyin!r}")
                ctx = Context()
                init_size(ctx)
                if rime.RimeGetContext(session, C.byref(ctx)):
                    rime.RimeFreeContext(C.byref(ctx))
                iterator = CandidateIterator()
                if not rime.RimeCandidateListBegin(session, C.byref(iterator)):
                    raise RuntimeError(
                        f"librime returned no candidate list for {pinyin!r}"
                    )
                page = []
                try:
                    while len(page) < 6 and rime.RimeCandidateListNext(
                        C.byref(iterator)
                    ):
                        page.append(iterator.candidate.text.decode("utf-8"))
                finally:
                    rime.RimeCandidateListEnd(C.byref(iterator))
                if not page:
                    raise RuntimeError(
                        f"librime returned an empty candidate list for {pinyin!r}"
                    )
                writer.writerow((pinyin, *page))
    finally:
        rime.RimeDestroySession(session)
        rime.RimeFinalize()


def prepare(
    pack: Path, user: Path, grammar: dict | None, max_homophones: int | None = None
) -> None:
    overlay = user / "build"
    overlay.mkdir(parents=True)
    for file in (pack / "build").glob("*.yaml"):
        if file.name == f"{SCHEMA}.schema.yaml":
            schema = yaml.safe_load(file.read_text(encoding="utf-8"))
            if grammar is None:
                schema.pop("grammar", None)
            else:
                schema["grammar"] = grammar
            if max_homophones is not None:
                schema["translator"]["max_homophones"] = max_homophones
            dest = overlay / file.name
            dest.write_text(
                yaml.safe_dump(schema, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
                newline="\n",
            )
        else:
            shutil.copyfile(file, overlay / file.name)


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file, delimiter="\t"))


def read_top1(path: Path, inputs: list[str]) -> list[str]:
    with path.open(encoding="utf-8", newline="") as file:
        rows = list(csv.reader(file, delimiter="\t"))
    if [row[0] for row in rows] != inputs:
        raise RuntimeError(f"candidate rows do not match input order: {path}")
    return [row[1] for row in rows]


def compare(args: argparse.Namespace) -> None:
    corpus = [row for path in args.corpus for row in read_rows(path)]
    inputs = [row["pinyin"] for row in corpus]
    inputs_file = args.out / "inputs.txt"
    args.out.mkdir(parents=True)
    inputs_file.write_text("\n".join(inputs) + "\n", encoding="ascii", newline="\n")
    patch = yaml.safe_load(args.config.read_text(encoding="utf-8"))["patch"]
    grammar = patch["grammar"]
    language = grammar["language"]
    model = args.pack / f"{language}.gram"
    if not model.is_file():
        raise FileNotFoundError(model)
    new_pack = args.new_pack or args.pack
    if args.new_pack:
        with model.open("rb") as before, (new_pack / model.name).open("rb") as after:
            if (
                file_digest(before, "sha256").digest()
                != file_digest(after, "sha256").digest()
            ):
                raise RuntimeError("new pack contains a different grammar model")
        compiled = yaml.safe_load(
            (new_pack / "build" / f"{SCHEMA}.schema.yaml").read_text(encoding="utf-8")
        )
        for key, value in grammar.items():
            if str(compiled["grammar"].get(key)) != str(value):
                raise RuntimeError(f"new pack does not contain the configured {key}")
        if compiled["translator"].get("max_homophones") != patch.get(
            "translator/max_homophones"
        ):
            raise RuntimeError(
                "new pack does not contain the configured homophone limit"
            )
    settings = {
        "no_model": None,
        "3801": {"language": language, **dict(zip(KEYS, POINT_3801, strict=True))},
        "4301": {"language": language, **dict(zip(KEYS, POINT_4301, strict=True))},
        "new": grammar,
    }
    arms = list(ARMS)
    paired_arms = list(PAIRED_ARMS)
    if args.pack_4801:
        settings["4801"] = {
            "language": language,
            **dict(zip(KEYS, POINT_4801, strict=True)),
        }
        arms.insert(3, "4801")
        if args.include_4801:
            paired_arms.insert(2, "4801")
    if args.pack_5201:
        settings["5201"] = {
            "language": language,
            **dict(zip(KEYS, POINT_5201, strict=True)),
        }
        arms.insert(len(arms) - 1, "5201")
        if args.include_5201:
            paired_arms.insert(len(paired_arms) - 1, "5201")
    rankings = {}
    for name in arms:
        user = args.out / name
        if name == "new":
            pack = new_pack
            max_homophones = patch.get("translator/max_homophones")
        elif name == "4801":
            pack = args.pack_4801
            max_homophones = 7
        elif name == "5201":
            pack = args.pack_5201
            max_homophones = 7
        else:
            pack = args.pack
            max_homophones = None
        prepare(pack, user, settings[name], max_homophones)
        output = args.out / f"{name}.tsv"
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            "replay",
            str(args.dll),
            str(pack),
            str(user),
            str(inputs_file),
            str(output),
        ]
        subprocess.run(command, check=True)
        rankings[name] = read_top1(output, inputs)
        logs = "\n".join(
            p.read_text(encoding="utf-8", errors="replace")
            for p in user.glob("*.INFO*")
        )
        loaded = "loading gram db" in logs
        if loaded != (settings[name] is not None):
            raise RuntimeError(f"{name}: unexpected grammar load status, check {user}")
    with (args.out / "paired.tsv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, delimiter="\t", lineterminator="\n")
        writer.writerow(("pinyin", "expected", *paired_arms))
        writer.writerows(
            (row["pinyin"], row["expected"], *candidates)
            for row, candidates in zip(
                corpus,
                zip(*(rankings[name] for name in paired_arms), strict=True),
                strict=True,
            )
        )
    expected = [row["expected"] for row in corpus]
    no_model_hits = [
        a == b for a, b in zip(rankings["no_model"], expected, strict=True)
    ]
    hits_4301 = [a == b for a, b in zip(rankings["4301"], expected, strict=True)]
    for name, candidates in rankings.items():
        hits = [a == b for a, b in zip(candidates, expected, strict=True)]
        broken = sum(
            before and not after
            for before, after in zip(no_model_hits, hits, strict=True)
        )
        lost_4301 = sum(
            before and not after for before, after in zip(hits_4301, hits, strict=True)
        )
        print(
            f"{name}: {sum(hits)}/{len(hits)} hits, {broken} regressions vs no_model, {lost_4301} lost vs 4301",
            flush=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dll", type=Path)
    parser.add_argument("--pack", type=Path)
    parser.add_argument("--pack-4801", type=Path)
    parser.add_argument("--include-4801", action="store_true")
    parser.add_argument("--pack-5201", type=Path)
    parser.add_argument("--include-5201", action="store_true")
    parser.add_argument("--new-pack", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--corpus", type=Path, action="append")
    parser.add_argument("--config", type=Path, default=CONFIG)
    if len(sys.argv) > 1 and sys.argv[1] == "replay":
        fast = sys.argv[-1] == "--fast"
        paths = sys.argv[2:-1] if fast else sys.argv[2:]
        replay(*(Path(value).resolve() for value in paths), fast=fast)
        return
    args = parser.parse_args()
    if not all((args.dll, args.pack, args.out, args.corpus)):
        parser.error("--dll, --pack, --out, and at least one --corpus are required")
    compare(args)


if __name__ == "__main__":
    main()
