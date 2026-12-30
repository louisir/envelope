"""Derive a separate D7 supplement without altering the original ledger."""
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import sys


def require(value, label):
    if not value:
        raise ValueError(label)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main(previous, output):
    before = json.loads(previous.read_bytes())
    items = before["instances"]
    require(len(items) == before["variants"] == 406 and before["parents"] == 176, "catalog")
    require(not before["first_stage_passed"] and not before["common_candidate"], "baseline")
    inputs = {"freeze.json": digest(output / "freeze.json")}
    root = Path(__file__).resolve().parents[4]
    frozen = json.loads((output / "freeze.json").read_bytes())
    require(all(digest(root / k) == v for k, v in frozen["source"].items()), "source")
    for name, expected in (("four", 30), ("catchup", 672), ("groups", 286)):
        folder = output / name
        proof = folder / ("pressure-verified.json" if name == "catchup" else "verified.json")
        data = json.loads(proof.read_bytes())
        require(data["real"] and not data["formal_case_passed"], name)
        require(data.get("signed", data.get("signed_posts")) == expected, "signed")
        require(data["trace"] == digest(folder / "trace.jsonl"), "trace")
        require(all(int(k) < 500 for k in data["statuses"]), "server error")
        results = 0
        errors = Counter()
        with (folder / "trace.jsonl").open("rb") as events:
            for line in events:
                event = json.loads(line)["data"]
                if "http" not in event:
                    continue
                if event["http"].endswith("/results"):
                    require(event["status"] == 200, "receipt failure")
                    results += 1
                if event["status"] >= 400:
                    errors[(event["status"], event["http"])] += 1
        require(results == expected, "receipt requests")
        require(set(errors) <= {(403, "/v2/accounts/devices/lookup"),
                                (409, "/v2/devices/register")}, "unexpected HTTP error")
        candidate = json.loads((folder / "candidate.json").read_bytes())
        require(candidate["frozen"] == frozen and candidate["vm"] and not candidate["probe"], "batch")
        require(all(digest(root / k) == v for k, v in candidate.get("extra", {}).items()), "extra")
        if name == "four":
            require(len(data["distinct_archives"]) == 8 and data["retained"] == 4, "four backups")
        elif name == "catchup":
            require(data["pressure"]["busy"] >= 95 and data["verified"] == 672, "load")
        else:
            require(data["automatic_writes"] == 12 and data["retained"] == 6, "group backups")
        for path in (proof, folder / "candidate.json", folder / "retired.json"):
            inputs[path.relative_to(output).as_posix()] = digest(path)
    touched = []
    for item in items:
        key = item["instance"]
        if item["case_id"] == "REC-04":
            require(item["scope"] == "未实现", key)
            item["scope"] = "部分"
            item["note"] = "多设备到期、关闭、未到期和轮换已测。自然调度、正式存储、磁盘满及单设备全矩阵待验"
        elif key == "MD-15_base":
            item["note"] += "。专项复测在中继与 etcd 同核满载时补收 220 条，无 503。整机满载另验"
        elif item["case_id"] == "GRP-09":
            require(item["scope"] == "部分", key)
            item["note"] += "。追加移除后群文本、附件与离线受众检查，自动归档恢复后再次核对"
        elif item["case_id"] == "MD-31" and key.split("_")[-1] in (
                "file", "offline", "ordinary", "verified", "consensus", "archive", "restore"):
            item["note"] += "。追加私聊及三类群自动归档与换机通信样本"
        else:
            continue
        item["evidence"] += "、D7追加"
        touched.append(key)
    counts = dict(Counter(r["scope"] for r in items))
    require(len(touched) == 23 and counts.get("部分") == 157 and not counts.get("未实现"), "delta")
    before["references"]["D7追加"] = "validation/D7-20261229-AUTOMATIC.md"
    before.update(counts=counts, priorities={
        p: dict(Counter(r["scope"] for r in items if r["priority"] == p))
        for p in before["priorities"]
    }, supplemental_inputs=inputs, previous_ledger_sha256=digest(previous), changed_instances=touched)
    dest = output / "ledger"
    dest.mkdir(exist_ok=False)
    (dest / "index.json").write_text(json.dumps(before, ensure_ascii=False, indent=2) + "\n", "utf8")
    with (dest / "instances.csv").open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(items[0]))
        writer.writeheader()
        writer.writerows(items)
    print(counts, len(touched), digest(dest / "index.json"))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))

