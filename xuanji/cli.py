#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玄玑命令行：python -m xuanji build | eval | ask <问题> | status"""
from __future__ import annotations

import json
import sys

from . import builder, config as C, engine, evaluate, retrieve


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv.pop(0) if argv else "status"
    if cmd == "build":
        builder.build()
    elif cmd == "eval":
        print(json.dumps(evaluate.run(), ensure_ascii=False, indent=2))
    elif cmd == "ask":
        r = engine.ask(" ".join(argv) or "西沙 1998 年热压力如何？")
        print(r.get("answer", ""))
        print("\n--- 来源 ---")
        for s in r.get("sources", []):
            print(f"  {s['id']} [{s['score']}] {s['source']}")
    elif cmd == "status":
        print(json.dumps({"model": C.MODEL_NAME, "version": C.VERSION,
                          "backend": engine._pick_backend(),
                          "kbExists": C.KB_PATH.exists(),
                          "evalExists": C.EVAL_PATH.exists()}, ensure_ascii=False, indent=2))
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
