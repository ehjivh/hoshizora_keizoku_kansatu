#!/usr/bin/env python3
"""生成済みGeoJSON・統計を検証し、リリース用パッケージを作成する。

元の変換プログラム（csv_to_geojson.php / csv_to_geojson.py / stats.php）は
変更しない。本スクリプトは GitHub Actions 上でそれらを実行した後に呼ばれ、
次を行う。

1. 生成物の存在・形式・件数整合を検証する（不整合があれば終了コード1）。
2. Python版を別ディレクトリで実行した結果が渡された場合は、
   PHP版（正本）とファイルごとのフィーチャ件数が一致するか照合する。
   ただし継続観察地点（continuous_points）の件数差は、元の両実装の
   地点キー丸め・備考欄の空白判定の差異で生じ得るため、失敗ではなく
   警告として manifest に記録する（2026-12-28 時点で PHP 725 / Python 726）。
3. dist/ に配布用ZIP、manifest.json、SHA256SUMS.txt、release-notes.md を作る。

使い方:
    python3 tools/build_release.py --version data-20261228-abcdef0 \
        --commit <sha> --python-geojson-dir /tmp/python-check/geojson
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PERIOD_RE = re.compile(r"^result_(\d{4}_[SW])\.csv$", re.IGNORECASE)
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# ZIPに同梱する、生成物以外のファイル（存在するものだけ入れる）。
PACKAGE_FILES = [
    "map.html",
    "README.md",
    "仕様書.md",
    "docs/automation.md",
    "csv_to_geojson.php",
    "csv_to_geojson.py",
    "stats.php",
    "prefectures.json",
    "N03-21_210101.json",
]


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_feature_collection(path: Path, errors: list[str]) -> list | None:
    """GeoJSONを読み、FeatureCollectionであることと座標の妥当性を確かめる。"""
    if not path.is_file():
        errors.append(f"生成物が存在しない: {path.relative_to(ROOT)}")
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        errors.append(f"JSONとして読めない: {path.relative_to(ROOT)} ({exc})")
        return None
    if data.get("type") != "FeatureCollection" or not isinstance(data.get("features"), list):
        errors.append(f"FeatureCollectionではない: {path.relative_to(ROOT)}")
        return None
    for i, feature in enumerate(data["features"]):
        geometry = feature.get("geometry") or {}
        if geometry.get("type") == "Point":
            coords = geometry.get("coordinates") or []
            if len(coords) != 2 or not all(isinstance(c, (int, float)) for c in coords):
                errors.append(f"{path.name}: feature[{i}] の座標が不正である")
                break
            lon, lat = coords
            if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                errors.append(f"{path.name}: feature[{i}] の座標が範囲外である ({lon}, {lat})")
                break
    return data["features"]


def validate(python_geojson_dir: Path | None) -> tuple[dict, list[str]]:
    """生成物を検証し、集計情報とエラーリストを返す。"""
    errors: list[str] = []
    csv_dir = ROOT / "csv"
    geojson_dir = ROOT / "geojson"

    csv_files = sorted(csv_dir.glob("*.csv")) if csv_dir.is_dir() else []
    if not csv_files:
        errors.append("csv/ に入力CSVが存在しない")
    periods: list[str] = []
    for csv_file in csv_files:
        match = PERIOD_RE.match(csv_file.name)
        if match:
            periods.append(match.group(1).upper())
        else:
            errors.append(f"入力CSVの命名規則 result_YYYY_S/W.csv に合わない: {csv_file.name}")
    periods.sort()

    counts: dict[str, int] = {}
    per_period_total = 0
    for period in periods:
        features = load_feature_collection(geojson_dir / f"result_{period}.geojson", errors)
        if features is not None:
            counts[f"result_{period}"] = len(features)
            per_period_total += len(features)

    all_features = load_feature_collection(geojson_dir / "all_points.geojson", errors)
    if all_features is not None:
        counts["all_points"] = len(all_features)
        if periods and len(all_features) != per_period_total:
            errors.append(
                f"all_points の件数 {len(all_features)} が時期別合計 {per_period_total} と一致しない"
            )

    continuous = load_feature_collection(geojson_dir / "continuous_points.geojson", errors)
    if continuous is not None:
        counts["continuous_points"] = len(continuous)
        for i, feature in enumerate(continuous):
            series = (feature.get("properties") or {}).get("時系列データ")
            if not isinstance(series, list) or not series:
                errors.append(f"continuous_points: feature[{i}] に時系列データがない")
                break

    for name in ("stats_pref", "stats_city"):
        features = load_feature_collection(geojson_dir / f"{name}.geojson", errors)
        if features is not None:
            counts[name] = len(features)

    # 統計ファイル
    stats_json = ROOT / "stats.json"
    if not stats_json.is_file():
        errors.append("生成物が存在しない: stats.json")
    else:
        try:
            parsed = json.loads(stats_json.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict) or not parsed:
                errors.append("stats.json が空、またはオブジェクトではない")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"stats.json がJSONとして読めない ({exc})")

    stats_csv = ROOT / "stats.csv"
    if not stats_csv.is_file():
        errors.append("生成物が存在しない: stats.csv")
    else:
        rows = list(csv.reader(io.StringIO(stats_csv.read_text(encoding="utf-8-sig"))))
        if len(rows) < 2 or rows[0][:2] != ["集計区分", "地域名"]:
            errors.append("stats.csv のヘッダまたは行数が不正である")
        else:
            counts["stats_rows"] = len(rows) - 1

    # Python版との件数照合（PHP版が正本、Python版は検証用）
    warnings: list[str] = []
    python_counts: dict[str, int] = {}
    if python_geojson_dir is not None:
        for name in [f"result_{p}" for p in periods] + ["all_points", "continuous_points"]:
            py_features = load_feature_collection(python_geojson_dir / f"{name}.geojson", errors)
            if py_features is None:
                continue
            python_counts[name] = len(py_features)
            if name in counts and len(py_features) != counts[name]:
                message = (
                    f"PHP版とPython版で件数が一致しない: {name}.geojson "
                    f"(PHP {counts[name]} / Python {len(py_features)})"
                )
                if name == "continuous_points":
                    # 元の両実装を残す方針のため、地点キーの丸め方式や
                    # 備考欄の空白判定の差異による件数差は警告にとどめる。
                    warnings.append(message)
                else:
                    errors.append(message)

    info = {
        "periods": periods,
        "counts": counts,
        "csv_files": csv_files,
        "warnings": warnings,
        "python_counts": python_counts,
    }
    return info, errors


def file_entry(path: Path) -> dict:
    return {
        "path": str(path.relative_to(ROOT)),
        "bytes": path.stat().st_size,
        "sha256": sha256_of(path),
    }


def build_package(version: str, commit: str, generated_at: datetime, info: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    periods: list[str] = info["periods"]
    counts: dict[str, int] = info["counts"]

    output_paths = sorted((ROOT / "geojson").glob("*.geojson")) + [ROOT / "stats.csv", ROOT / "stats.json"]
    manifest = {
        "name": "hoshizora_keizoku_kansatu",
        "version": version,
        "commit": commit,
        "generated_at": generated_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "periods": periods,
        "counts": counts,
        "generators": {
            "canonical": ["php csv_to_geojson.php", "php stats.php > stats.csv"],
            "verification": ["python3 csv_to_geojson.py (件数照合のみ)"],
        },
        "python_counts": info.get("python_counts", {}),
        "verification_warnings": info.get("warnings", []),
        "inputs": [file_entry(p) for p in info["csv_files"]],
        "outputs": [file_entry(p) for p in output_paths],
        "credits": [
            "観測データ: 環境省「星空の明るさ調査」",
            "行政区域境界: 出典：国土交通省 国土数値情報（行政区域データ）を加工して作成"
            "（smartnews-smri/japan-topography 経由）",
        ],
    }
    manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    (out_dir / "manifest.json").write_text(manifest_text, encoding="utf-8")

    zip_name = f"hoshizora_keizoku_kansatu-{version}.zip"
    zip_path = out_dir / zip_name
    prefix = f"hoshizora_keizoku_kansatu-{version}"
    # ZIP内タイムスタンプを生成時刻に固定し、再実行時の差分を抑える。
    zip_date = generated_at.timetuple()[:6]
    if zip_date[0] < 1980:
        zip_date = (1980, 1, 1, 0, 0, 0)

    entries: list[tuple[str, Path | None, str | None]] = []
    for path in output_paths:
        entries.append((f"{prefix}/{path.relative_to(ROOT)}", path, None))
    for csv_file in info["csv_files"]:
        entries.append((f"{prefix}/csv/{csv_file.name}", csv_file, None))
    for rel in PACKAGE_FILES:
        path = ROOT / rel
        if path.is_file():
            entries.append((f"{prefix}/{rel}", path, None))
    entries.append((f"{prefix}/manifest.json", None, manifest_text))
    entries.sort(key=lambda item: item[0])

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for arcname, path, text in entries:
            zip_info = zipfile.ZipInfo(arcname, date_time=zip_date)
            zip_info.external_attr = 0o644 << 16
            zip_info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zip_info, path.read_bytes() if path is not None else text.encode("utf-8"))

    sums = "".join(
        f"{sha256_of(out_dir / name)}  {name}\n" for name in (zip_name, "manifest.json")
    )
    (out_dir / "SHA256SUMS.txt").write_text(sums, encoding="utf-8")

    period_rows = "\n".join(
        f"| {period} | {counts.get(f'result_{period}', '-')} |" for period in periods
    )
    notes = f"""# 星空の明るさ調査 GeoJSONデータ {version}

環境省「星空の明るさ調査」のCSVを、GitHub Actions上で自動生成したデータ一式である。

- 生成日時（UTC）: {manifest['generated_at']}
- 元コミット: `{commit}`
- 収録時期: {', '.join(periods)}
- 全観測点（all_points）: {counts.get('all_points', '-')} 件
- 継続観察地点（continuous_points）: {counts.get('continuous_points', '-')} 件

## 時期別件数

| 調査時期 | 件数 |
| --- | ---: |
{period_rows}

## 同梱物

- `geojson/result_YYYY_S.geojson` / `result_YYYY_W.geojson`: 時期別観測点
- `geojson/all_points.geojson`: 全時期統合
- `geojson/continuous_points.geojson`: 継続観察地点の時系列集計
- `geojson/stats_pref.geojson` / `stats_city.geojson`: 県別・市町村別統計付き境界
- `stats.csv` / `stats.json`: 地方別・県別・市町村別の基本統計量
- `map.html`: 地図表示（ZIPを展開し、同じ階層構成のまま開く）
- `csv/`: 入力CSV、`csv_to_geojson.php` / `csv_to_geojson.py` / `stats.php`: 変換プログラム
- `manifest.json`: 入出力ファイルのSHA-256と件数

生成はPHP版（`csv_to_geojson.php`、`stats.php`）を正本とし、Python版
（`csv_to_geojson.py`）は件数照合に用いた。継続観察地点の件数差のみは
両実装の差異として警告を `manifest.json` に記録し、それ以外の検証に
失敗した場合はリリースされない。

## クレジット

- 観測データ: 環境省「星空の明るさ調査」
- 行政区域境界: 出典：国土交通省 国土数値情報（行政区域データ）を加工して作成
  （[smartnews-smri/japan-topography](https://github.com/smartnews-smri/japan-topography) 経由。
  二次利用時は[国土数値情報の利用約款](https://nlftp.mlit.go.jp/ksj/other/yakkan.html)に従うこと）
"""
    (out_dir / "release-notes.md").write_text(notes, encoding="utf-8")
    print(f"packaged {zip_path} ({zip_path.stat().st_size} bytes)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True, help="リリース版数（タグ名）")
    parser.add_argument("--commit", default="", help="生成元コミットSHA")
    parser.add_argument("--python-geojson-dir", type=Path, default=None,
                        help="Python版の出力ディレクトリ（件数照合用）")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "dist")
    parser.add_argument("--generated-at", default=None,
                        help="生成日時 ISO8601（省略時は現在時刻UTC）")
    args = parser.parse_args()

    if not VERSION_RE.match(args.version):
        print(f"error: 版数の形式が不正である: {args.version}", file=sys.stderr)
        return 2
    if args.generated_at:
        generated_at = datetime.fromisoformat(args.generated_at.replace("Z", "+00:00"))
        if generated_at.tzinfo is None:
            generated_at = generated_at.replace(tzinfo=timezone.utc)
        generated_at = generated_at.astimezone(timezone.utc).replace(tzinfo=None)
    else:
        generated_at = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)

    info, errors = validate(args.python_geojson_dir)
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    for warning in info.get("warnings", []):
        print(f"warning: {warning}")
    print(f"validation ok: periods={info['periods']} counts={info['counts']}")
    build_package(args.version, args.commit, generated_at, info, args.out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
