# -*- coding: utf-8 -*-
"""统一数据调度层：所有训练脚本 / 大模型读取语料的唯一入口。

用法（Python）：
    from coral_data import CoralData
    cd = CoralData()
    rows = cd.query(task="species_id", split="train", quality_min=0.3, exclude_duplicate=True)
    # rows 为 dict 列表，每项含 file/species/tasks/split/scene/quality/...

用法（命令行）：
    python coral_data.py stats          # 全库统计
    python coral_data.py query --task species_id --split train --min-quality 0.3
    python coral_data.py export --task species_id --out DATA/exports/species

设计要点：
1. 单一事实来源：DATA/annotations/unified_index.jsonl，不再各自扫描目录。
2. 按任务取数：task 过滤（species_id / bleach_grade / predator_id / benthic_id / scene / turbidity）。
3. 防泄漏：split 已在索引里确定性划分，调用方只按 split 取。
4. 质量闸门：quality_min + exclude_duplicate + exclude_low，一行开关。
5. 导出分类视图：export 生成按物种分目录的符号链接/复制清单，不改原始文件。
"""
import json, argparse, shutil, sys
from pathlib import Path
from collections import Counter

ROOT = Path("D:/blue-coral-guardian")
INDEX = ROOT / "DATA/annotations/unified_index.jsonl"
TASKS = ["species_id", "bleach_grade", "predator_id", "benthic_id", "scene", "turbidity"]

class CoralData:
    def __init__(self, index_path=None):
        p = Path(index_path) if index_path else INDEX
        if not p.exists():
            raise FileNotFoundError(f"统一索引不存在：{p}，请先运行 build_unified_annotations.py")
        self.rows = []
        with p.open(encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line: continue
                try: self.rows.append(json.loads(line))
                except Exception: pass

    def query(self, task=None, library=None, split=None, species=None, genus=None,
              scene=None, turbidity=None, grade=None, quality_min=None,
              exclude_duplicate=True, exclude_low=True, exclude_aquarium=True,
              license_only=False):
        """按条件取数；所有闸门默认为训练安全值。"""
        out = []
        for r in self.rows:
            if task and task not in r.get("tasks", []): continue
            if library and r.get("library") != library: continue
            if split and r.get("split") != split: continue
            if species and r.get("species") != species: continue
            if genus and r.get("genus") != genus: continue
            if scene and r.get("scene") != scene: continue
            if turbidity and r.get("turbidity") != turbidity: continue
            if grade and r.get("health", {}).get("grade") != grade: continue
            q = r.get("quality", {}) or {}
            if exclude_low and q.get("low"): continue
            if quality_min is not None and float(q.get("score", 0)) < quality_min: continue
            if exclude_duplicate and r.get("flags", {}).get("duplicate"): continue
            if license_only and r.get("provenance", {}).get("license_missing"): continue
            if exclude_aquarium and r.get("scene") == "aquarium": continue
            out.append(r)
        return out

    def stats(self):
        c = Counter()
        for r in self.rows:
            c["total"] += 1
            c["lib:" + r.get("library", "?")] += 1
            c["split:" + r.get("split", "?")] += 1
            c["scene:" + r.get("scene", "?")] += 1
            for t in r.get("tasks", []): c["task:" + t] += 1
            if r.get("quality", {}).get("low"): c["low_quality"] += 1
            if r.get("flags", {}).get("duplicate"): c["duplicate"] += 1
            if r.get("provenance", {}).get("license_missing"): c["license_missing"] += 1
        return dict(sorted(c.items()))

    def export(self, task, out_dir, fmt="list", min_quality=0.3):
        """导出分类视图。fmt=list 写清单（不复制图片）；fmt=copy 复制并按物种分目录。
        仅种类库/hq库带质量分；其余库无 score 时自动降级为不过滤质量。"""
        out = ROOT / out_dir
        out.mkdir(parents=True, exist_ok=True)
        has_score = any(r.get("quality", {}).get("score") is not None
                        for r in self.rows if task in r.get("tasks", []))
        eff_min = min_quality if has_score else None
        rows = self.query(task=task, quality_min=eff_min)
        by_split = {}
        for r in rows:
            by_split.setdefault(r["split"], []).append(r)
        manifest = out / f"{task}_export.jsonl"
        with manifest.open("w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        if fmt == "copy":
            for split, items in by_split.items():
                sd = out / split
                for r in items:
                    sp = r["species"] or "unknown"
                    td = sd / sp
                    td.mkdir(parents=True, exist_ok=True)
                    src = Path(r["file"])
                    if src.exists():
                        dst = td / src.name
                        if not dst.exists():
                            shutil.copy2(src, dst)
        summary = {"task": task, "rows": len(rows),
                   "by_split": {k: len(v) for k, v in by_split.items()},
                   "manifest": str(manifest)}
        (out / "export_report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary

def main():
    ap = argparse.ArgumentParser(description="珊瑚语料统一调度层")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stats")
    q = sub.add_parser("query")
    q.add_argument("--task", choices=TASKS)
    q.add_argument("--split", choices=["train", "val", "test"])
    q.add_argument("--min-quality", type=float, default=None)
    q.add_argument("--limit", type=int, default=5)
    e = sub.add_parser("export")
    e.add_argument("--task", required=True, choices=TASKS)
    e.add_argument("--out", required=True)
    e.add_argument("--fmt", choices=["list", "copy"], default="list")
    e.add_argument("--min-quality", type=float, default=0.3)
    a = ap.parse_args()
    cd = CoralData()
    if a.cmd == "stats":
        print(json.dumps(cd.stats(), ensure_ascii=False, indent=2))
    elif a.cmd == "query":
        rows = cd.query(task=a.task, split=a.split, quality_min=a.min_quality)
        print(f"命中 {len(rows)} 张")
        for r in rows[:a.limit]:
            print(f"  {r['file']} | {r['species']} | {r['split']} | {r['scene']} | score={r.get('quality',{}).get('score')}")
    elif a.cmd == "export":
        print(json.dumps(cd.export(a.task, a.out, a.fmt, a.min_quality), ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
