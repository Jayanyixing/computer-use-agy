#!/usr/bin/env python3
"""Audit an exhibition-board PSD: must be layered, tidy, and free of leftover AI/default layers.

Usage:
    uv run --with psd-tools python scripts/psd_audit.py board.psd [--json]

Exit code 0 = no FAIL, 1 = at least one FAIL, 2 = cannot read file.
"""
import argparse
import json
import re
import sys

try:
    from psd_tools import PSDImage
except ImportError:  # pragma: no cover
    sys.stderr.write("psd-tools is required: uv run --with psd-tools python scripts/psd_audit.py <file>\n")
    sys.exit(2)

DEFAULT_NAME_RE = re.compile(
    r"^(图层|layer|圖層|形状|shape|rectangle|矩形|ellipse|椭圆|group|组)\s*\d+$"
    r"|(拷贝|copy|副本)(\s*\d+)?$",
    re.IGNORECASE,
)
GENERATIVE_RE = re.compile(r"generative|生成式|firefly|midjourney|stable ?diffusion|dall[- ]?e|\bai\b", re.IGNORECASE)
PLACEHOLDER_RE = re.compile(r"lorem ipsum|在此输入|输入文字|your text here|placeholder|标题文字", re.IGNORECASE)

MIN_LAYERS = 8
MIN_GROUPS = 3


def walk(container, depth=0, path=""):
    for layer in container:
        p = f"{path}/{layer.name}" if path else layer.name
        yield layer, depth, p
        if layer.is_group():
            yield from walk(layer, depth + 1, p)


def audit(path):
    psd = PSDImage.open(path)
    report = {
        "file": path,
        "size_px": [psd.width, psd.height],
        "color_mode": getattr(psd.color_mode, "name", str(psd.color_mode)),
        "depth": psd.depth,
        "counts": {"layers": 0, "groups": 0, "text": 0, "smart_objects": 0, "adjustments": 0, "masked": 0},
        "top_level": [layer.name for layer in psd],
        "fail": [],
        "warn": [],
    }
    c = report["counts"]
    default_named, generative, empty, placeholders = [], [], [], []

    for layer, _depth, p in walk(psd):
        if layer.is_group():
            c["groups"] += 1
        else:
            c["layers"] += 1
        kind = layer.kind
        if kind == "type":
            c["text"] += 1
            try:
                if PLACEHOLDER_RE.search(layer.text or ""):
                    placeholders.append(p)
            except Exception:
                pass
        elif kind == "smartobject":
            c["smart_objects"] += 1
        elif kind not in ("pixel", "group", "shape"):
            c["adjustments"] += 1
        if layer.has_mask():
            c["masked"] += 1
        if DEFAULT_NAME_RE.search(layer.name.strip()):
            default_named.append(p)
        if GENERATIVE_RE.search(layer.name):
            generative.append(p)
        if kind == "pixel" and (layer.width == 0 or layer.height == 0):
            empty.append(p)

    only_background = c["layers"] <= 1 and c["groups"] == 0
    if only_background:
        report["fail"].append("PSD 是拼合的（只有一个图层）：必须交付分层 PSD")
    if c["layers"] < MIN_LAYERS:
        report["fail"].append(f"图层太少（{c['layers']} < {MIN_LAYERS}）：展板元素没有分层")
    if c["groups"] < MIN_GROUPS:
        report["fail"].append(f"图层组太少（{c['groups']} < {MIN_GROUPS}）：按版面区域分组")
    if c["text"] == 0:
        report["fail"].append("没有可编辑文字图层：文字被栅格化或做成了位图")
    if generative:
        report["fail"].append(f"残留生成式/AI 命名图层 {len(generative)} 个：{generative[:10]}")
    if placeholders:
        report["fail"].append(f"占位文字 {len(placeholders)} 处：{placeholders[:10]}")
    if default_named:
        report["warn"].append(f"默认命名图层 {len(default_named)} 个，请按内容重命名：{default_named[:15]}")
    if empty:
        report["warn"].append(f"空图层 {len(empty)} 个，请删除：{empty[:10]}")
    if c["smart_objects"] == 0:
        report["warn"].append("没有智能对象：图片建议以智能对象置入")
    if c["adjustments"] == 0 and c["masked"] == 0:
        report["warn"].append("没有调整图层或蒙版：调色/裁切可能是破坏性的")
    if not any(re.search(r"参考线|网格|guide|grid", n, re.IGNORECASE) for n in report["top_level"]):
        report["warn"].append("没有「参考线与网格」组：建议保留排版骨架")
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("psd")
    ap.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = ap.parse_args()
    try:
        r = audit(args.psd)
    except Exception as e:
        sys.stderr.write(f"无法读取 PSD：{e}\n")
        return 2
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print(f"文件：{r['file']}")
        print(f"尺寸：{r['size_px'][0]}×{r['size_px'][1]} px  模式：{r['color_mode']}  位深：{r['depth']}")
        print("统计：" + "  ".join(f"{k}={v}" for k, v in r["counts"].items()))
        print("顶层：" + " | ".join(r["top_level"]))
        for m in r["fail"]:
            print(f"FAIL  {m}")
        for m in r["warn"]:
            print(f"WARN  {m}")
        print("结果：" + ("FAIL" if r["fail"] else "PASS"))
    return 1 if r["fail"] else 0


if __name__ == "__main__":
    sys.exit(main())
