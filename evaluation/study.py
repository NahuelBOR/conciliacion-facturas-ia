import argparse
import csv
import statistics
from collections import defaultdict
from pathlib import Path

from app.domain import Document
from app.pdf import read_pdf
from app.services import CORPUS, CORPUS_FILES
from app.settings import Settings
from app.store import Store, encode, now
from evaluation.run import read, save

PAIRS = (
    ("holdout-01", "holdout-02", "Coincidencia exacta"),
    ("holdout-03", "holdout-04", "Coincidencia exacta"),
    ("holdout-05", "holdout-07", "Descripción abreviada"),
    ("holdout-06", "holdout-08", "Renglones desordenados"),
    ("holdout-09", "holdout-12", "Cantidad diferente"),
)
CSV_KEYS = [
    "participant",
    "pair",
    "case",
    "mode",
    "sequence",
    "human_seconds",
    "corrections",
    "model_wait_seconds",
    "url",
]


def plan(participant, start_assisted):
    rows = []
    for index, (first, second, focus) in enumerate(PAIRS, 1):
        assisted_first = (index % 2 != 0) == start_assisted
        order = ("assisted", "manual") if assisted_first else ("manual", "assisted")
        if start_assisted:
            first, second = second, first
        for sequence, (mode, case) in enumerate(zip(order, (first, second), strict=True), 1):
            rows.append(
                {
                    "participant": participant,
                    "pair": index,
                    "case": case,
                    "mode": mode,
                    "sequence": sequence,
                    "human_seconds": "",
                    "corrections": "",
                    "model_wait_seconds": "",
                    "url": "",
                }
            )
            print(f"Par {index} · {focus} · turno {sequence}: {case} · {mode}")
            print(f"  {CORPUS / case}")
    return rows


def seed_assisted(rows, progress_path, base_url):
    saved = read(progress_path)["inputs"]
    assisted = [row for row in rows if row["mode"] == "assisted"]
    if any(not {"order", "invoice"} <= saved.get(row["case"], {}).keys() for row in assisted):
        raise ValueError("El progreso de OpenRouter debe incluir la extracción de todos los casos asistidos.")
    settings = Settings.load()
    store = Store(settings.data_dir, settings.tolerance)
    for row in assisted:
        data = saved[row["case"]]
        uploads, docs, reports = {}, {}, {}
        for kind, filename in CORPUS_FILES.items():
            pdf = (CORPUS / row["case"] / filename).read_bytes()
            uploads[kind] = (filename, pdf)
            docs[kind] = Document.model_validate(data[kind]["document"])
            reports[kind] = (encode(read_pdf(pdf)), None)
        case_id = store.create(uploads, "demo", settings.reviewer, docs, reports)
        with store.tx(True) as db:
            suggestions = data.get("suggestions", {}).get("links", {})
            db.execute("UPDATE cases SET suggestions=? WHERE id=?", (encode(suggestions), case_id))
            store.event(
                db,
                case_id,
                "Extracción de evaluación recuperada",
                {"Caso": row["case"], "Modelo": data["invoice"]["metadata"]["returned"]},
            )
        row["url"] = f"{base_url.rstrip('/')}/casos/{case_id}"
        row["model_wait_seconds"] = sum(item["metadata"]["latency_ms"] for item in data.values()) / 1000
        print(f"Asistido {row['case']}: {row['url']}")


def measure(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        data = list(csv.DictReader(stream))
    if not data:
        raise ValueError("El CSV no contiene mediciones.")
    pairs = defaultdict(dict)
    for entry in data:
        pair = int(entry["pair"])
        mode = entry["mode"]
        if not (1 <= pair <= len(PAIRS)) or mode not in {"manual", "assisted"}:
            raise ValueError("Par o modalidad fuera del protocolo.")
        options = PAIRS[pair - 1][:2]
        if not entry["participant"].strip() or entry["case"] not in options:
            raise ValueError("Identificador de participante o caso inválido.")
        index = (entry["participant"], pair)
        if mode in pairs[index]:
            raise ValueError("Hay mediciones repetidas para el mismo participante, par y modalidad.")
        pairs[index][mode] = {
            "case": entry["case"],
            "sequence": int(entry["sequence"]),
            "human_s": float(entry["human_seconds"]),
            "corrections": int(entry["corrections"]),
            "model_wait_s": float(entry["model_wait_seconds"] or 0),
        }

    records = []
    for (participant, pair), modes in pairs.items():
        if set(modes) != {"manual", "assisted"}:
            raise ValueError("Cada par medido debe tener un caso manual y uno asistido.")
        manual, assisted = modes["manual"], modes["assisted"]
        if manual["case"] == assisted["case"] or {manual["sequence"], assisted["sequence"]} != {1, 2}:
            raise ValueError("Usá dos casos distintos en cada par y sequence 1 y 2.")
        for row in (manual, assisted):
            if not (
                0 < row["human_s"] < 86400 and 0 <= row["model_wait_s"] < 86400 and row["corrections"] >= 0
            ):
                raise ValueError("Completá tiempos positivos y cantidades de correcciones no negativas.")
        if manual["model_wait_s"] != 0:
            raise ValueError("La revisión manual no tiene espera por el modelo.")
        records.append(
            {
                "participant": participant,
                "pair": pair,
                "manual": manual,
                "assisted": assisted,
                "reduction_pct": 100 * (1 - assisted["human_s"] / manual["human_s"]),
            }
        )

    return {
        "format": "human-study",
        "title": "Revisión manual frente a revisión asistida",
        "date": now(),
        "version": "protocolo 1.0",
        "cases": records,
        "summary": {
            "pairs": len(records),
            "participants": len({row["participant"] for row in records}),
            "manual_median_s": round(statistics.median(row["manual"]["human_s"] for row in records), 2),
            "assisted_median_s": round(statistics.median(row["assisted"]["human_s"] for row in records), 2),
            "median_reduction_pct": round(statistics.median(row["reduction_pct"] for row in records), 2),
            "manual_corrections": sum(row["manual"]["corrections"] for row in records),
            "assisted_corrections": sum(row["assisted"]["corrections"] for row in records),
            "model_wait_s": round(sum(row["assisted"]["model_wait_s"] for row in records), 2),
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Prepara y resume mediciones de revisión humana.")
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("plan")
    prepare.add_argument("--participant", default="P01")
    prepare.add_argument("--assisted-first", action="store_true")
    prepare.add_argument(
        "--seed-assisted", type=Path, help="Prepara casos con extracciones reales de un progreso."
    )
    prepare.add_argument("--base-url", default="http://127.0.0.1:8000")
    prepare.add_argument("--out", type=Path, default=Path("artifacts/estudio.csv"))
    summarize = commands.add_parser("report")
    summarize.add_argument("csv", type=Path)
    summarize.add_argument("--out", type=Path, default=Path("artifacts/estudio.json"))
    args = parser.parse_args()
    if args.command == "plan":
        if args.out.exists():
            parser.error("El CSV ya existe. Elegí otro archivo --out.")
        rows = plan(args.participant, args.assisted_first)
        if args.seed_assisted:
            seed_assisted(rows, args.seed_assisted, args.base_url)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=CSV_KEYS)
            writer.writeheader()
            writer.writerows(rows)
    else:
        save(args.out, measure(args.csv))
    print(args.out)


if __name__ == "__main__":
    main()
