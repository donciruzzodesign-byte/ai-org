# 今夜の1本 早見カード 仕上げ Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 作成済みの13枚のカード（`output/line-tokuten-card/`）を、オーナーの写真・ラベル確認・13番の中身が届いた時点で、安全に完成・書き出せる状態にする。

**Architecture:** 既存の `build.py`（`cards.json` → HTML → Chrome ヘッドレスで PNG）に、公開前チェック（`check.py`）、写真の拡張子ゆらぎ対応とHTMLエスケープ、配布用書き出しを足す。オーナーの入力（綴り・13番・写真）は `cards.json` と `photos/` に入れるだけで済む形にする。

**Tech Stack:** Python 3（標準ライブラリのみ）、Google Chrome ヘッドレス、pytest。

**Spec:** `docs/superpowers/specs/2026-11-27-line-tokuten-card-design.md`

> 注意：作業ディレクトリ `output/line-tokuten-card/` は `.gitignore` の `output/` に含まれる（Git管理外）。コードとテストはコミットされない。コミット対象は `docs/` 配下の設計書とこの計画書だけで、コミットはオーナーが依頼したときにだけ行う。

## Global Constraints

- 画像サイズは **1080×1350**、全 **13枚**、ID は `01-cover`〜`13-line`（`02-howto`、`03-curry`、`04-karaage`、`05-tempura`、`06-pasta`、`07-cheese`、`08-yakiniku`、`09-price`、`10-labels-type`、`11-labels-taste`、`12-self`）。
- **完成版に「確認中」「（仮）」「◯」「探し中」の文字を残さない**（綴りは実物のラベルで確定できなければ、カタカナ名のみ載せるか、銘柄を差し替える）。
- 取り扱い店は **カルディのみ**（オーナー決定）。
- 公式ストアの商品画像は使わない。写真は `photos/` のオーナー撮影分のみ。
- 全カードの注記に「飲酒は適量を。妊娠中・運転前は控えましょう」を入れる。
- ai-org は Public リポジトリ。秘密情報（APIキー等）を含めない。

## Review Focus

- 写真のファイル名の拡張子が `.jpg` 以外（`.JPG`、`.jpeg`、`.png`、`.webp`）：何も表示されず点線枠のまま残る。→ 拡張子違いでも拾う（Task 2）。
- ワイン名・産地に `&`、`<`、`>`、`"` を含む（例：`Cà Bell'Albero`、`Brut & Co.`）：HTMLが崩れる。→ ワイン欄だけエスケープ（Task 2）。
- イタリア語のアクセント付き文字（è、à、ò、ì、ù）：表示が欠ける、またはフォントが変わる。→ 書き出した画像で目視確認（Task 4）。
- ワイン名が長く、3行に折り返して注記と重なる：→ チェックで警告（Task 1）。
- 綴りを確認できないまま「確認中」の画像を配布してしまう：→ 書き出しを拒否（Task 3）。

---

### Task 1: 公開前チェック `check.py`

**Files:**
- Create: `output/line-tokuten-card/check.py`
- Test: `output/line-tokuten-card/test_check.py`

**Interfaces:**
- Produces: `find_blockers(cards: list[dict]) -> list[str]` — 各要素は `"{id}: {理由}"`。カード全フィールド（ネストした `wine1`/`wine2`、`items` 内を含む）の文字列を走査し、`確認中`、`（仮）`、`◯`、`探し中` を含むものを1件ずつ報告する。ワイン名（`wine1.name`/`wine2.name`）が36文字を超える場合は `"{id}: ワイン名が長すぎます（{n}文字）"` を報告する。
- Produces: `missing_photos(cards: list[dict], root: Path) -> list[str]` — `hero_photo`、`wine1.photo`、`wine2.photo` で指定されたパスのうち、`root` に（拡張子ゆらぎを含めて）存在しないものを返す。拡張子の判定は Task 2 の `find_photo` を使う。
- CLI: `python3 check.py` が上記2つの結果を表示し、blocker があれば終了コード 1。

- [ ] **Step 1: 失敗するテストを書く**（`test_check.py`）

```python
from check import find_blockers

def test_placeholder_in_wine_name_is_blocker():
    cards = [{"id": "04-karaage", "wine1": {"name": "（イタリア語の綴り：確認中）"}}]
    assert any("04-karaage" in b and "確認中" in b for b in find_blockers(cards))

def test_placeholder_nested_in_items_is_blocker():
    cards = [{"id": "13-line", "items": [{"head": "（仮）今週の1本"}]}]
    assert find_blockers(cards)

def test_clean_cards_have_no_blockers():
    cards = [{"id": "03-curry", "title": "カレー", "wine1": {"name": "Primitivo"}}]
    assert find_blockers(cards) == []

def test_long_wine_name_is_flagged():
    cards = [{"id": "07-cheese", "wine2": {"name": "A" * 37}}]
    assert any("長すぎ" in b for b in find_blockers(cards))
```

- [ ] **Step 2: 実行して失敗を確認**

Run: `cd output/line-tokuten-card && python3 -m pytest test_check.py -v`
Expected: FAIL（`ModuleNotFoundError: No module named 'check'`）

- [ ] **Step 3: `check.py` に `find_blockers` を実装する**

カード辞書を再帰的に歩き、文字列に禁止語が含まれていれば報告する。`missing_photos` は Task 2 のあとで実装する（それまでは未実装でよい）。

- [ ] **Step 4: テストが通ることを確認**

Run: `python3 -m pytest test_check.py -v`
Expected: 4 passed

- [ ] **Step 5: 現在の `cards.json` でCLIを実行し、結果を確認**

Run: `python3 check.py`
Expected: 「確認中」「（仮）」を含むカード（03〜08の綴り、13番）が報告され、終了コード 1。

---

### Task 2: 写真の拡張子ゆらぎとHTMLエスケープ（`build.py`）

**Files:**
- Modify: `output/line-tokuten-card/build.py`（`slot` と `render`）
- Modify: `output/line-tokuten-card/check.py`（`missing_photos` を追加）
- Test: `output/line-tokuten-card/test_build.py`

**Interfaces:**
- Produces: `find_photo(root: Path, path: str | None) -> str | None` — `path`（例：`photos/03-curry-wine1.jpg`）の拡張子を除いた名前で、`.jpg`/`.jpeg`/`.png`/`.webp` を大文字小文字を区別せず探し、見つかった相対パスを返す。無ければ `None`。
- Produces: `esc(text: str) -> str` — `html.escape(text, quote=True)`。`render` はワイン欄（`name`/`kana`/`origin`/`price`）にだけ適用する（`title` などは `<br>` を使うので適用しない）。
- Produces: `missing_photos(cards, root)`（`check.py`）。

- [ ] **Step 1: 失敗するテストを書く**（`test_build.py`）

```python
from pathlib import Path
from build import find_photo, esc, render

def test_find_photo_accepts_other_extension(tmp_path):
    (tmp_path / "photos").mkdir()
    (tmp_path / "photos" / "03-curry-wine1.JPEG").write_bytes(b"x")
    assert find_photo(tmp_path, "photos/03-curry-wine1.jpg") == "photos/03-curry-wine1.JPEG"

def test_find_photo_missing_returns_none(tmp_path):
    assert find_photo(tmp_path, "photos/none.jpg") is None

def test_esc_handles_ampersand_and_angle_brackets():
    assert esc("Brut & <Co.>") == "Brut &amp; &lt;Co.&gt;"

def test_render_escapes_wine_name_but_keeps_title_br():
    card = {"type": "menu", "theme": "green", "id": "x", "title": "A<br>B",
            "wine1": {"name": "Brut & Co."}, "wine2": {}}
    html = render(card)
    assert "Brut &amp; Co." in html and "A<br>B" in html
```

- [ ] **Step 2: 実行して失敗を確認**

Run: `python3 -m pytest test_build.py -v`
Expected: FAIL（`find_photo`/`esc` が未定義）

- [ ] **Step 3: `find_photo`・`esc` を実装し、`slot` と `render` から使う**

`slot` は `find_photo` が返したパスで `<img>` を作る。`render` のワイン欄に `esc` を適用する。`render` は `ROOT` ではなく引数で `root` を受けられるようにはしない（テストでは `tmp_path` を `find_photo` に直接渡す）。

- [ ] **Step 4: `check.py` に `missing_photos` を実装する**

`hero_photo`、`wine1.photo`、`wine2.photo` を集め、`find_photo(root, p) is None` のものを返す。

- [ ] **Step 5: テストが通ることを確認**

Run: `python3 -m pytest test_check.py test_build.py -v`
Expected: すべて passed

---

### Task 3: 配布用の書き出し（チェックに通らなければ拒否）

**Files:**
- Modify: `output/line-tokuten-card/build.py`
- Test: `output/line-tokuten-card/test_build.py`

**Interfaces:**
- Consumes: `check.find_blockers(cards) -> list[str]`、`check.missing_photos(cards, root) -> list[str]`。
- Produces: `export_final(root: Path, cards: list[dict]) -> Path` — blocker または写真の欠けがあれば `SystemExit` に報告文を載せて終了（書き出さない）。無ければ `root/配布用/` に全カードのPNGを `01.png`〜`13.png`（`no` を2桁にしたファイル名）でコピーし、そのパスを返す。
- CLI: `python3 build.py --export`。

- [ ] **Step 1: 失敗するテストを書く**

```python
import pytest
from build import export_final

def test_export_refuses_when_blockers_exist(tmp_path):
    cards = [{"id": "04-karaage", "no": "04", "wine1": {"name": "（イタリア語の綴り：確認中）"}}]
    with pytest.raises(SystemExit):
        export_final(tmp_path, cards)
    assert not (tmp_path / "配布用").exists()

def test_export_copies_pngs_when_clean(tmp_path):
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "03-curry.png").write_bytes(b"png")
    cards = [{"id": "03-curry", "no": "03", "title": "カレー"}]
    out = export_final(tmp_path, cards)
    assert (out / "03.png").exists()
```

- [ ] **Step 2: 実行して失敗を確認**

Run: `python3 -m pytest test_build.py -v`
Expected: FAIL（`export_final` が未定義）

- [ ] **Step 3: `export_final` を実装する**

先にチェック2種を実行し、1件でもあれば報告文を `SystemExit` に渡す。通れば `dist/{id}.png` を `配布用/{no}.png` へコピーする（先に `build.py` で書き出し済みである前提。`dist/` に無い場合は報告して終了）。

- [ ] **Step 4: テストが通ることを確認**

Run: `python3 -m pytest -v`
Expected: すべて passed

---

### Task 4: オーナーの入力を反映して完成させる（依存：オーナーの作業）

**Files:**
- Modify: `output/line-tokuten-card/cards.json`
- Add（オーナー）: `output/line-tokuten-card/photos/`

**Interfaces:**
- Consumes: オーナーが渡す、ボトルのラベル写真（表・裏）、完成した料理写真・ボトル写真、13番の決定内容。
- Produces: blocker・写真欠けが0件の `cards.json` と、`配布用/01.png`〜`13.png`。

- [ ] **Step 1: ラベル写真から、各ワインの綴りを確定する**

表ラベル・裏ラベルの写真を読み取り、銘柄名（`name`）、産地・品種・格付け（`origin`）を、ラベル通りの表記で `cards.json` に入れる。読み取れない項目は推測せず、カタカナ名のみにするか、オーナーに差し替えを相談する。ネロ・ダーヴォラの格付け（IGT／DOC Sicilia）は、ラベルで1つに絞る。

- [ ] **Step 2: 13番カードの中身を、オーナーの決定どおりに書き換える**

`13-line` の `title`/`lead`/`items`/`button`/`note` から「（仮）」を除く。QRやURLを画像に入れるかも、オーナーの決定に従う。

- [ ] **Step 3: 写真を `photos/` に置く**

名前は `cards.json` の `hero_photo`/`wine1.photo`/`wine2.photo` のとおり（拡張子は問わない）。

- [ ] **Step 4: チェックを実行**

Run: `python3 check.py`
Expected: blocker 0 件・写真欠け 0 件、終了コード 0。

- [ ] **Step 5: 書き出して目視確認**

Run: `python3 build.py && open -a Preview dist/*.png`
確認する点：アクセント付き文字（è、à など）が欠けていないか、ワイン名が3行に折り返していないか、写真が切れていないか、注記と重なっていないか。

- [ ] **Step 6: 配布用に書き出す**

Run: `python3 build.py --export`
Expected: `output/line-tokuten-card/配布用/01.png`〜`13.png` ができる。

- [ ] **Step 7: オーナーの最終確認**

オーナーが全13枚を確認し、ソムリエが内容を最終監修する。LINE公式アカウントの登録時メッセージへの画像設定は、オーナーが行う（実機で1080×1350が切れずに見えるかも、そのときに確認）。

---

## Self-Review

- **Spec coverage**: 第4節アンチゴール（確認できていない綴りの掲載）→Task 1・3。第8節の綴り・格付け・飲酒注意・画像権利→Task 1・4。第10節の残り作業（13番、ボトル、ラベル確認、写真、最終確認、配布設定）→Task 4。取り扱い店（カルディのみ）・公開時期（すぐ）→Global Constraints。成城石井・イオンは任意のため、タスクにしていない。
- **Types**: `find_blockers(cards)`・`missing_photos(cards, root)`・`find_photo(root, path)`・`esc(text)`・`export_final(root, cards)` の名前と引数は、定義と使用で一致。
- **Proportion**: 設計書より短く、コードは署名とテストのみ。
