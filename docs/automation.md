# 自動生成とリリースの設計

GitHub Actions（`.github/workflows/generate-and-release.yml`）により、
入力CSVからGeoJSON・統計を自動生成し、検証を通ったものだけを
GitHub Releaseとして公開する。元の変換プログラム
`csv_to_geojson.php`、`csv_to_geojson.py`、`stats.php` は変更せず、
従来どおり手元でも実行できる。

## 全体の流れ

```text
csv/result_YYYY_S.csv, result_YYYY_W.csv（入力・手で追加する）
        │
        ▼
[generate ジョブ] contents: read
  1. PHP 8.3（mbstring）と Python 3.12 を用意する
  2. 元プログラム3点の構文を確認する
  3. 既存の geojson/・stats.csv・stats.json を消す
     （古い生成物が残っていて成功扱いになる事故を防ぐ）
  4. PHP版で生成する（正本）
       php csv_to_geojson.php
       php stats.php > stats.csv
  5. Python版を隔離ディレクトリで実行する（検証用）
       python3 csv_to_geojson.py
  6. tools/build_release.py で検証し、配布パッケージを作る
        │
        ├─ generated-data アーティファクト（geojson/・stats.csv・stats.json）
        └─ release-package アーティファクト（dist/ 一式）
        ▼
[commit-back ジョブ] contents: write
  生成物を main へコミットバックする（差分がある場合のみ）。
  map.html が ./geojson/ を参照するため、リポジトリ内の生成物も最新に保つ。
        ▼
[release ジョブ] contents: write
  生成物を含むコミットを指すタグで GitHub Release を作成する。
```

## トリガーと動作

| トリガー | 生成・検証 | コミットバック | リリース |
| --- | --- | --- | --- |
| `main` への push（下記パス変更時） | する | する | する |
| pull_request（下記パス変更時） | する | しない | しない |
| workflow_dispatch（手動） | する | 入力で選択（既定: する） | 入力で選択（既定: する） |

push / pull_request の対象パスは `csv/**`、`csv_to_geojson.php`、
`csv_to_geojson.py`、`stats.php`、`prefectures.json`、
`N03-21_210101.json`、`map.html`、`tools/**`、
`.github/workflows/generate-and-release.yml` である。
README等の文書だけの変更では生成もリリースもしない。

同じブランチの実行は直列化される（PRのみ古い実行をキャンセルする）。
コミットバックのコミットには `[skip ci]` を付け、加えて
`GITHUB_TOKEN` による push ではワークフローが再実行されないため、
自動コミットが次の自動生成を呼ぶ循環は起きない。

## 正本と検証

- **正本はPHP版**である。配布物・コミットバックされる生成物は
  `csv_to_geojson.php` と `stats.php` の出力である。
- **Python版は検証用**である。隔離ディレクトリで実行し、
  時期別と `all_points` のフィーチャ件数がPHP版と一致しなければ失敗として、
  コミットバックもリリースもしない。`continuous_points` の件数差だけは
  警告として `manifest.json` に記録する。元の両実装を残す方針であり、
  地点キーの丸め方式や備考欄の空白判定の差異で継続観察地点の
  グルーピングが変わり得るためである（2026-12-28 の初回実行では
  PHP版725件・Python版726件で、時期別と `all_points` は8014件で一致した）。
  件数照合にとどめるのは、両実装で日時表記などの細部が異なり得るためである。
- `tools/build_release.py` の検証項目:
  - 入力CSVが `result_YYYY_S.csv` / `result_YYYY_W.csv` の命名に従うこと
  - 時期別GeoJSON、`all_points`、`continuous_points`、
    `stats_pref`、`stats_city` が存在し、FeatureCollectionであること
  - ポイント座標が経度・緯度の範囲内にあること
  - `all_points` の件数が時期別件数の合計と一致すること
  - 継続観察地点の各フィーチャに時系列データがあること
  - `stats.json` が読めること、`stats.csv` のヘッダと行が正しいこと
  - PHP版とPython版の時期別・`all_points` 件数が一致すること
    （`continuous_points` の件数差は警告として記録する）

## リリース

### 版数

- 手動実行で指定した版数をそのままタグ名にする
  （使える文字は英数字と `.` `_` `-`、先頭は英数字）。
- 指定がない場合（push時を含む）は
  `data-YYYYMMDD-<生成元コミットの短縮SHA>` を自動採番する。
  データの版数であり、プログラムのセマンティックバージョニングではない。
- 同じ版数のリリースが既にある場合は、新規作成せず
  アセットを差し替え、タイトルと本文を更新する（再実行で冪等）。

### アセット

| ファイル | 内容 |
| --- | --- |
| `hoshizora_keizoku_kansatu-<版数>.zip` | データ一式（下記） |
| `manifest.json` | 版数、生成日時、元コミット、収録時期、件数、入出力のSHA-256 |
| `SHA256SUMS.txt` | ZIPと manifest.json のSHA-256 |
| `release-notes.md` | リリース本文（時期別件数、同梱物、クレジット） |

ZIPの中身は `hoshizora_keizoku_kansatu-<版数>/` 配下に、
`geojson/` 一式、`stats.csv`、`stats.json`、`map.html`、
入力 `csv/`、変換プログラム3点、境界データ2点、README、仕様書、
本書、`manifest.json` を含む。展開してそのまま `map.html` を開けば地図が表示され、
変換プログラムも同梱されるため、入力CSVから再生成もできる。

リリースのタグは、コミットバック後のコミット（生成物を含む）を指す。
コミットバックを無効にして手動実行した場合は、実行したコミットを指す。

## 新しい調査結果を追加する手順

1. 環境省のCSVを `csv/result_YYYY_S.csv`（夏）または
   `csv/result_YYYY_W.csv`（冬）として追加し、`main` へ push する。
2. Actionsが自動生成・検証し、生成物をコミットバックして、
   新しいリリースを公開する。手元での生成・コミットは不要である。
3. 失敗した場合はActionsのログで原因を確認する。検証失敗時は
   コミットバックもリリースも行われないため、既存の生成物と
   最新リリースはそのまま残る。

特定の版数で公開したい場合や、生成だけ確認したい場合は、
Actionsタブから「GeoJSON自動生成とリリース」を手動実行し、
版数・リリース有無・コミットバック有無・プレリリース指定を選ぶ。

## 権限と安全性

- `generate` ジョブは `contents: read` のみで、書き込みは
  `commit-back` と `release` の2ジョブに分離している。
- 手動入力の版数は環境変数経由で受け取り、形式を検証してから使う
  （シェルへの直接展開をしない）。
- コミットバックは生成元コミットに固定して行う。実行中に `main` が
  進んでいた場合は push が失敗して可視化され、後続の実行が再生成する。
- 外部アクションは `actions/checkout`、`actions/setup-python`、
  `actions/upload-artifact`、`actions/download-artifact`、
  `shivammathur/setup-php` のみを使う。

## クレジット

- 観測データ: 環境省「星空の明るさ調査」
- 行政区域境界（`prefectures.json`、`N03-21_210101.json` および
  それを用いた `stats_pref.geojson`、`stats_city.geojson`）:
  出典：国土交通省 国土数値情報（行政区域データ）を加工して作成
  （[smartnews-smri/japan-topography](https://github.com/smartnews-smri/japan-topography) 経由。
  二次利用時は[国土数値情報の利用約款](https://nlftp.mlit.go.jp/ksj/other/yakkan.html)に従うこと）

このクレジットはリリース本文と `manifest.json` にも自動で含まれる。
