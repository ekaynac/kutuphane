#!/usr/bin/env python3
"""Write the kstd.yaml files of the sample books (kstd/0.3, docs/guide/kstd.md at v1.2.1).

Maintainer tool. Only the standard library. Run it after you change a sample file:

    python3 demo/core/kstd_yaz.py

The seed does not run it. The seed runs `kutuphane kstd-check` on every folder, so a stale digest stops the seed.
`_ik-v1` is the first version of `ik-el-kitabi`: the same files plus one file that the demo later erases by law.
"""
import hashlib
import json
from pathlib import Path

VERI = Path(__file__).resolve().parent.parent / "veri"
OWNER = "Örnek Lojistik A.Ş."
OWNER_ISSUER = f"{OWNER} <kurumsal@ornek-lojistik.example>"
INTERNAL = "LicenseRef-Ornek-Dahili"
REVIEWER = "Mert Kaya <mert.kaya@ornek-lojistik.example>"  # a made-up person

AI_OPEN = {"search": "y", "ai_input": "y", "train": "n"}
AI_NO_INPUT = {"search": "y", "ai_input": "n", "train": "n"}

# folder -> manifest. `files`: extra source folders that join the file set (the kstd.yaml lands in `folder`).
BOOKS = {
    "tanitim": {
        "issuer": OWNER_ISSUER, "license": "CC-BY-4.0", "holder": OWNER, "ai_use": AI_OPEN, "personal_data": "no",
        "items": {},
    },
    "sirket-el-kitabi": {
        "issuer": OWNER_ISSUER, "license": INTERNAL, "holder": OWNER, "ai_use": AI_OPEN, "personal_data": "no",
        "items": {},
    },
    "ik-el-kitabi": {
        "issuer": OWNER_ISSUER, "license": INTERNAL, "holder": OWNER, "ai_use": AI_OPEN, "personal_data": "no",
        "items": {
            "maas-bantlari.md": {"ai_use": AI_NO_INPUT},
            "kisisel-veri-ornegi.md": {"ai_use": AI_NO_INPUT, "personal_data": "yes"},
        },
    },
    "_ik-v1": {
        "issuer": OWNER_ISSUER, "license": INTERNAL, "holder": OWNER, "ai_use": AI_OPEN, "personal_data": "no",
        "also": "ik-el-kitabi",
        "items": {
            "maas-bantlari.md": {"ai_use": AI_NO_INPUT},
            "kisisel-veri-ornegi.md": {"ai_use": AI_NO_INPUT, "personal_data": "yes"},
            "ayrilan-calisan-mektubu.md": {"ai_use": AI_NO_INPUT, "personal_data": "yes"},
        },
    },
    "teknik-notlar": {
        "issuer": OWNER_ISSUER, "license": INTERNAL, "holder": OWNER, "ai_use": AI_OPEN, "personal_data": "no",
        "items": {
            "kuyruk-tikanmasi.md": {"origin": "assisted", "reviewed_by": REVIEWER},
            "yedekten-donus.md": {"origin": "model"},
        },
    },
    "tedarikci-paketi": {
        "issuer": "Kuzey Paletleme Ltd. <bilgi@kuzey-paletleme.example>", "license": "CC-BY-4.0",
        "holder": "Kuzey Paletleme Ltd.", "ai_use": AI_OPEN, "personal_data": "no", "items": {},
    },
}


def q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)  # a JSON string is a YAML double-quoted string


def ai_use(terms: dict) -> str:
    return "{" + ", ".join(f"{k}: {v}" for k, v in terms.items()) + "}"


def files_of(name: str, spec: dict) -> dict[str, Path]:
    found = {}
    for folder in (spec.get("also"), name):
        if folder:
            for path in sorted((VERI / folder).rglob("*")):
                if path.is_file() and path.name != "kstd.yaml":
                    found[path.relative_to(VERI / folder).as_posix()] = path
    return found


def manifest(name: str, spec: dict) -> str:
    lines = ["standard: kstd/0.3", f"issuer: {q(spec['issuer'])}", "issued: 2026-12-01", "rights:",
             f"  license: {spec['license']}", f"  holder: {q(spec['holder'])}",
             f"  ai_use: {ai_use(spec['ai_use'])}", f"  personal_data: {spec['personal_data']}",
             "notices:", f"  - {q('Kurgusal örnek veri: ' + spec['holder'])}", "items:"]
    for rel, path in sorted(files_of(name, spec).items()):
        item = spec["items"].get(rel, {})
        origin = item.get("origin", "human")
        lines += [f"  - path: {q(rel)}", f"    digest: sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}",
                  f"    origin: {origin}", "    valid_from: 2026-01-01"]
        if origin == "human":
            lines.append(f"    confirmed_by: {q('user:demo.kurator')}")
        if "reviewed_by" in item:
            lines.append(f"    reviewed_by: {q(item['reviewed_by'])}")
        rights = {}
        if "ai_use" in item:
            rights["ai_use"] = ai_use(item["ai_use"])
        if "personal_data" in item:
            rights["personal_data"] = item["personal_data"]
        if rights:
            lines.append("    rights: {" + ", ".join(f"{k}: {v}" for k, v in rights.items()) + "}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    for book, book_spec in BOOKS.items():
        (VERI / book / "kstd.yaml").write_text(manifest(book, book_spec), encoding="utf-8")
        print(f"wrote {book}/kstd.yaml")
