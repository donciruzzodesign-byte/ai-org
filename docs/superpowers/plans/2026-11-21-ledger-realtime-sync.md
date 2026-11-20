# ワイン台帳リアルタイム同期 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** ワイン台帳(Obsidian保管庫)を、制作・投稿の実態とほぼ同時に更新される状態にする(新規ファイル検知、投稿済みの自動反映、着手宣言の安全な更新、整合チェック)。

**Architecture:** 既存の常駐プロセス `runner.py`(launchd の LaunchAgent が KeepAlive・RunAtLoad で起動済み)に `schedule` のジョブを足し、数分おきにポーリングする。別の監視デーモンは作らない(Mac再起動後も既存の仕組みで動き、iCloud 同期下のファイルでも fswatch 等より壊れにくいため。これは計画者の判断)。書き込みは `vault.py` に足す flock 付きの安全な操作だけを通し、自動で確定できないものは追記専用の `05_未確認キュー.md` に積む。ロジックは新規 `scripts/ledger_sync.py` にまとめる。

**Tech Stack:** Python 3 標準ライブラリ(`fcntl`, `os.replace`, `unicodedata`)、既存の `schedule`、`tools_instagram.fetch_recent_media`、pytest。

**Spec:** ワイン台帳(保管庫)の `Claude outputs/ledger_sync_request.md`(リポジトリ外。パスは `WINE_VAULT_PATH` 配下で、コミットしない)。関連設計書: `docs/superpowers/specs/2026-11-04-wine-memory-hub-design.md`

## Global Constraints

- ai-org は Public リポジトリ。保管庫の中身・実パス・APIキーをコミットしない。`.env` と `secrets/` は読まない・触らない。テストは必ず `tmp_path` を使う。
- `01_台帳/B-roll.md` と `01_台帳/投稿テーマ.md` は ai-org の追記専用。行の書き換え・削除をしない。
- デスクトップと保管庫の既存ファイルを移動・コピー・削除しない。台帳には「場所」だけを書く。
- 台帳が無い・書き込めないときも例外を出さず、既存の週次タスクを止めない(`vault.py` の「台帳なし」動作を維持)。
- 保管庫のパスは `vault.vault_path()`(環境変数 `WINE_VAULT_PATH`)から取る。コード内にユーザー固有の実パスを書かない。
- コーヒー関連は触らない(`AI会社` 保管庫の管轄)。
- 台帳の粒度は「シリーズ・回・州」。ファイル単位の行を作らない。
- 既存テストを壊さない。実行は `python3 -m pytest tests/ -v`。
- 台帳の列: `名称｜種類｜切り口(一言)｜作成日｜場所｜使用状況`(`vault.SEP = "｜"`、B-roll のみ5列)。
- 使用状況の語彙は既存グラフが読む `投稿済み` / `未投稿` / `制作済み` / `登録済み` / `保存先未確認`(`scripts/build_wine_graph.py` の `_status_of` は「未投稿」「投稿済」の部分一致で判定する)。

## Review Focus

- iCloud 同期の途中状態: 中に `*.icloud` のプレースホルダがある、または最終更新から120秒未満のフォルダは、登録せず次回に回す。
- 競合コピー(`… 2.md`、`… 2` で終わるフォルダ名): 台帳に登録せずキューへ。
- キューの再追記: 同じ未確認項目を3分ごとのスキャンで毎回追記しない(`種類＋場所`で重複排除)。
- 初回実行の洪水: `Claude outputs/` の既存約90件を一気にキューへ積まない(初回は基準として記録するだけ)。
- 投稿照合のあいまいさ: 候補が複数、または0件なら自動更新せずキューへ。更新は確信できる1件のときだけ。
- macOS のパスの Unicode 正規化(NFC/NFD)の違いで、登録済みの場所を未登録と誤判定しない。
- 台帳ファイルの途中書き込みを他のプロセスが読んで壊す: 書き換えは一時ファイル→`os.replace`、全体を flock で直列化。

## ファイル構成

- Modify: `vault.py` — flock 付きの追記、行の使用状況更新、行削除(追記専用ファイルは拒否)
- Create: `scripts/ledger_sync.py` — 着手宣言、キュー、新規検知、投稿照合、整合チェック、CLI
- Modify: `runner.py` — スケジュール登録と、週次タスクの着手宣言ラッパー
- Modify: `scripts/backfill_wine_vault.py`, `scripts/import_notion_to_vault.py`, `scripts/init_wine_vault.py` — `DEFAULT_VAULT` を `vault.vault_path()` 優先に
- Modify: `CLAUDE.md` — スケジュール表と環境変数の記載
- Test: `tests/test_vault.py`, `tests/test_ledger_sync.py`(新規)

---

### Task 1: vault.py の安全な書き込み(ロックと行更新)

**Files:**
- Modify: `vault.py`
- Test: `tests/test_vault.py`

**Interfaces:**
- Produces:
  - `vault.file_lock(path: str)` — コンテキストマネージャ。`path + ".lock"` を `fcntl.flock(LOCK_EX)` で排他する(保管庫内に `.lock` を作らないよう、ロックファイルはシステムの一時ディレクトリ配下にパスのハッシュ名で置く。これは計画者の判断)。ロック取得に失敗したら `OSError` を投げる。
  - `vault.append_row(...)` — 既存シグネチャのまま、内部で `file_lock` を使う(失敗時は従来どおり `False`)。
  - `vault.update_row_status(vault: Optional[str], ledger_file: str, name: str, location: str, new_status: str) -> bool` — `名称`(列0)と`場所`(列4)が一致する行の最終列を差し替える。`ledger_file in {"B-roll.md", "投稿テーマ.md"}` なら何もせず `False`。行が無い・保管庫なしも `False`。一時ファイルに書いて `os.replace`。
  - `vault.all_rows(vault: Optional[str], ledger_file: str) -> list` — `read_rows(..., limit=10**6)` の別名(整合チェックと照合で使う)。

- [ ] **Step 1: 失敗するテストを書く** — `tests/test_vault.py` に追加:
  - `test_update_row_status_rewrites_only_matching_row`: 2行追記し、1行目の使用状況だけが `投稿済み(2026-11-20)` に変わり、他の行・ヘッダ行は不変。
  - `test_update_row_status_refuses_append_only_files`: `投稿テーマ.md` と `B-roll.md` は `False` を返し、ファイルが変わらない。
  - `test_update_row_status_returns_false_when_no_match_or_no_vault`。
  - `test_concurrent_appends_do_not_lose_rows`: `multiprocessing` で4プロセスが各25行を同じファイルへ `append_row` し、最後に `read_rows(limit=10**6)` が100行で、全行が6列。
- [ ] **Step 2: 失敗を確認** — `python3 -m pytest tests/test_vault.py -v` → 新規テストが FAIL。
- [ ] **Step 3: 実装** — 上記シグネチャで `vault.py` に追加し、`append_row` をロック内で書くようにする。
- [ ] **Step 4: 通過を確認** — `python3 -m pytest tests/test_vault.py -v` → 全PASS。
- [ ] **Step 5: コミット** — `git add vault.py tests/test_vault.py` → `git commit -m "feat: 台帳の書き込みをflockで直列化し、使用状況の行更新を追加する"`(末尾に system-reminder 指定の Co-Authored-By 行)

---

### Task 2: 着手宣言(02_進行中.md)とキュー(05_未確認キュー.md)

**Files:**
- Create: `scripts/ledger_sync.py`
- Test: `tests/test_ledger_sync.py`

**Interfaces:**
- Consumes: `vault.file_lock`, `vault.vault_path`
- Produces(すべて保管庫なし・書き込み不可のとき例外を出さず `False`/何もしない):
  - `declare_start(vault: Optional[str], who: str, what: str, today: Optional[str] = None) -> bool` — `誰｜何を｜開始日` を `02_進行中.md` の末尾に追記(ロック内)。ファイルが無ければヘッダ付きで作る。同じ `誰｜何を` の行が既にあれば追記しない。
  - `declare_done(vault: Optional[str], who: str, what: str) -> bool` — 一致する行を削除(一時ファイル→`os.replace`、ロック内)。ヘッダと説明文は残す。
  - `work_declared(vault: Optional[str], who: str, what: str)` — コンテキストマネージャ。入るとき `declare_start`、抜けるとき(例外時も)`declare_done`。保管庫関連の失敗は握りつぶす。
  - `queue_add(vault: Optional[str], kind: str, summary: str, location: str, reason: str, now: Optional[str] = None) -> bool` — `05_未確認キュー.md` に `日時｜種類｜内容｜場所｜理由` を追記専用で積む。`種類` と `場所` が同じ行が既にあれば `False` で何もしない(NFC正規化して比較)。

- [ ] **Step 1: 失敗するテストを書く** — `tests/test_ledger_sync.py`:
  - `test_declare_start_then_done_roundtrip`: 宣言→行が1つ→完了→行が0、ヘッダは残る。
  - `test_declare_start_is_idempotent_for_same_who_what`。
  - `test_two_processes_declare_concurrently_without_corruption`: 2プロセスが各20件を宣言→各自完了し、最終的に行が0件でファイルが壊れていない。
  - `test_work_declared_removes_line_even_on_exception`。
  - `test_work_declared_with_no_vault_does_not_raise`。
  - `test_queue_add_dedupes_by_kind_and_location`: 同じ(種類,場所)を2回→1行。NFD表記の場所で2回目を渡しても重複扱い。
  - `test_queue_add_is_append_only`: 既存行が変わらない。
- [ ] **Step 2: 失敗を確認** — `python3 -m pytest tests/test_ledger_sync.py -v` → FAIL(モジュールなし)。
- [ ] **Step 3: 実装** — 上記シグネチャで `scripts/ledger_sync.py` を作る(先頭で `sys.path` に ai-org 直下を足すのは `import_notion_to_vault.py` と同じ書き方)。
- [ ] **Step 4: 通過を確認** — `python3 -m pytest tests/test_ledger_sync.py -v` → 全PASS。
- [ ] **Step 5: コミット** — `git add scripts/ledger_sync.py tests/test_ledger_sync.py` → `git commit -m "feat: 着手宣言と未確認キューをロック付きで安全に更新する"`

---

### Task 3: 新規ファイル・フォルダの検知と台帳への反映

**Files:**
- Modify: `scripts/ledger_sync.py`
- Test: `tests/test_ledger_sync.py`

**Interfaces:**
- Consumes: `queue_add`, `vault.append_row`, `vault.all_rows`、`scripts.backfill_wine_vault` の `_plan` の分類規則(講座の回・州・リール・カルーセル・配布物)。分類の関数が private なので、`_plan` を1フォルダ分類できる公開関数 `classify(name: str, path: str, parent_name: str) -> tuple` に切り出して backfill 側も使う(挙動は変えない。`tests/test_backfill_wine_vault.py` が通ること)。
- Produces:
  - `SEEN_FILE = "output/.ledger_sync_seen.json"`(リポジトリ直下の `output/`。Git管理外)。
  - `is_ready(path: str, now: float, quiet_seconds: int = 120) -> bool` — フォルダ/ファイル内に `*.icloud` が無く、配下の最終更新が `quiet_seconds` 以上前なら True。
  - `is_conflict_copy(name: str) -> bool` — 拡張子を除いた名前が ` 2`(半角スペース+数字)で終わる、または ` のコピー`/`conflicted copy` を含む。
  - `scan_new(vault: Optional[str], roots: list, seen_path: str, now: Optional[float] = None, dry_run: bool = False) -> dict` — `roots` の直下の子(フォルダ/ファイル。`.`始まりと名前に `CHIAVE` を含むものは無視)を対象にする。戻り値は `{"registered": [...], "queued": [...], "waiting": [...], "baseline": bool}`。
    - `seen_path` が無い初回は、いまある子を全部 `seen` に記録するだけ(`baseline: True`、台帳・キューには何も書かない)。
    - 2回目以降、`seen` に無い子について: `is_ready` が False なら `waiting`(`seen` に入れない=次回再判定)。競合コピーはキュー(理由「競合コピーの可能性」)。`classify` がシリーズ/州/回/配布物に確定し、かつ中身が1ファイル以上なら `vault.append_row` で台帳へ(`登録済み`)。それ以外(未分類、`Claude outputs` 配下、単体ファイル)は `queue_add`。処理した子は `seen` に追加。
    - 登録済みの場所(NFC正規化して比較)は二重登録しない。
  - `DEFAULT_ROOTS(vault) -> list` — `[<vault>/Claude outputs, backfill.DEFAULT_ARCHIVE]`(存在するものだけ)。

- [ ] **Step 1: 失敗するテストを書く**(`tmp_path` に偽の保管庫と偽のアーカイブを作る):
  - `test_first_scan_only_records_baseline_and_writes_nothing`: 既存3フォルダ→`baseline True`、台帳・キューが空。
  - `test_new_series_folder_is_registered_after_baseline`: 基準後に `リール素材/新シリーズ/a.mp4` を作り、mtime を古くして `scan_new` → `シリーズ.md` に1行、場所は絶対パス、使用状況 `登録済み`。
  - `test_new_folder_under_claude_outputs_is_queued_not_ledgered`。
  - `test_recent_or_icloud_placeholder_folder_waits`: mtime が新しい/`.x.icloud` を含むフォルダは `waiting` で、台帳・キュー・seen に載らない。次回(時間経過後)に処理される。
  - `test_conflict_copy_goes_to_queue`: 名前 `memo 2.md`。
  - `test_repeated_scan_does_not_requeue_same_item`: 3回続けて実行してもキュー1行。
  - `test_nfd_path_already_registered_is_not_duplicated`。
  - `test_chiave_and_dotfiles_are_ignored`。
  - `test_scan_with_missing_vault_or_roots_returns_empty_without_raising`。
- [ ] **Step 2: 失敗を確認** — `python3 -m pytest tests/test_ledger_sync.py tests/test_backfill_wine_vault.py -v`。
- [ ] **Step 3: 実装** — `classify` を backfill から切り出し、`scan_new` ほかを `scripts/ledger_sync.py` に実装。
- [ ] **Step 4: 通過を確認** — 同じコマンドで全PASS(backfill の既存テストも)。
- [ ] **Step 5: コミット** — `git commit -m "feat: 新規フォルダを検知して台帳またはキューへ反映する"`(対象ファイルを add してから)

---

### Task 4: 投稿状況の自動更新(Instagram照合)

**Files:**
- Modify: `scripts/ledger_sync.py`
- Test: `tests/test_ledger_sync.py`

**Interfaces:**
- Consumes: `tools_instagram.fetch_recent_media(ig_user_id, access_token, since_date) -> list[{"id","permalink","timestamp","caption","media_product_type"}]`、`tools_instagram.to_jst_date_str(timestamp)`、`vault.all_rows`、`vault.update_row_status`、`queue_add`。
- Produces:
  - `PENDING_WORDS = ("未投稿", "制作済み", "叩き台", "キャプション作成済み")` — これらを使用状況に含み、かつ `投稿済` を含まない行が照合の対象。
  - `match_post(row: list, media_items: list) -> tuple[Optional[dict], str]` — 確信できる1件なら `(media, "")`、そうでなければ `(None, 理由)`。判定: 行の名称から括弧内・記号・「リール/カルーセル」等の種別語・数字だけの語を除いた**意味のある語(2文字以上)**を取り、各投稿のキャプションに含まれる語の割合が `0.6` 以上、かつ投稿日(JST)が行の作成日以降の投稿のみを候補にする。候補がちょうど1件で、2位との差が明確(2位の割合が `0.4` 未満)なら確定。候補0件は理由「該当する投稿が見つからない」、複数は「候補が複数」。
  - `reconcile_posts(vault: Optional[str], media_items: list, dry_run: bool = False) -> dict` — 対象台帳は `シリーズ.md`・`州別.md`・`講座の回.md`・`配布物.md`(追記専用の2ファイルは対象外)。確定なら `update_row_status(..., f"投稿済み({日付} {permalink})")`、確定できなければ `queue_add(kind="投稿照合", ...)`。戻り値 `{"updated": [...], "queued": [...]}`。
  - `fetch_media_for_reconcile(env: Optional[dict] = None, days: int = 60) -> Optional[list]` — `META_ACCESS_TOKEN` と `META_IG_USER_ID` が揃わなければ `None`(スキップ)。揃っていれば `fetch_recent_media` で過去 `days` 日分を取る。例外は握りつぶして `None`(ネットワーク失敗で週次タスクを止めない)。

- [ ] **Step 1: 失敗するテストを書く**(Meta は呼ばず、`media_items` を直接渡す):
  - `test_confident_single_match_updates_status_to_posted_with_date_and_url`: 「泡の細かさで選ぶ プロセッコ vs フランチャコルタ(リール6枚)」の行と、キャプションに「プロセッコ」「フランチャコルタ」「泡」を含む1投稿 → 使用状況が `投稿済み(2026-11-… https://…)`、他の行は不変。
  - `test_post_before_creation_date_is_not_a_candidate`。
  - `test_two_plausible_posts_go_to_queue_not_updated`。
  - `test_no_match_goes_to_queue_once`(2回実行してもキュー1行)。
  - `test_rows_already_posted_are_skipped`。
  - `test_append_only_ledgers_are_never_modified`(`投稿テーマ.md` の未投稿行は変わらない)。
  - `test_fetch_media_returns_none_without_token`、`test_fetch_media_swallows_network_errors`(`fetch_recent_media` を例外を投げるものに差し替え)。
- [ ] **Step 2: 失敗を確認** — `python3 -m pytest tests/test_ledger_sync.py -v`。
- [ ] **Step 3: 実装**(上記シグネチャ。語の抽出は `re` と `unicodedata.normalize("NFKC")` で足りる)。
- [ ] **Step 4: 通過を確認** — 全PASS。
- [ ] **Step 5: コミット** — `git commit -m "feat: Instagramの投稿を台帳の使用状況へ自動反映する(あいまいなものはキューへ)"`

---

### Task 5: 整合チェック

**Files:**
- Modify: `scripts/ledger_sync.py`
- Test: `tests/test_ledger_sync.py`

**Interfaces:**
- Consumes: `vault.all_rows`, `queue_add`
- Produces: `check_integrity(vault: Optional[str], today: Optional[str] = None, stale_days: int = 14) -> dict` — 全台帳(B-roll 以外。B-roll は列構成が別)を読み、次を `queue_add(kind="整合チェック", ...)` に積む。戻り値は `{"missing_path": n, "unconfirmed_location": n, "stale_status": n}`。
  - 場所がパス(`/` 始まり)で、実在しない → 理由「場所が存在しない」。
  - 場所に `保存先未確認` を含む(列4)→ 理由「保存先が未確認のまま」。
  - 使用状況が `PENDING_WORDS` を含み、作成日から `stale_days` 日以上たつ → 理由「使用状況が古い可能性」。
  - 同じ(種類,場所)は重複排除される(Task 2 の `queue_add`)ため、毎日走らせても増え続けない。場所が URL(`http` 始まり)の行は存在確認しない。

- [ ] **Step 1: 失敗するテストを書く**: `test_missing_path_is_queued`, `test_unconfirmed_location_is_queued`, `test_stale_pending_status_is_queued`, `test_url_locations_are_not_path_checked`, `test_second_run_adds_nothing`, `test_check_integrity_without_vault_returns_zeros`。
- [ ] **Step 2: 失敗を確認** — `python3 -m pytest tests/test_ledger_sync.py -v`。
- [ ] **Step 3: 実装**。
- [ ] **Step 4: 通過を確認**。
- [ ] **Step 5: コミット** — `git commit -m "feat: 台帳の整合チェックを追加する"`

---

### Task 6: runner への組み込みとCLI・ドキュメント

**Files:**
- Modify: `runner.py`(`schedule` 登録は 628〜648 行付近、`notion_import_task` が同型のお手本)
- Modify: `scripts/ledger_sync.py`(CLI)、`scripts/backfill_wine_vault.py` / `scripts/import_notion_to_vault.py` / `scripts/init_wine_vault.py`(`DEFAULT_VAULT`)、`CLAUDE.md`
- Test: `tests/test_runner.py`(既存の書き方に合わせる)、`tests/test_ledger_sync.py`

**Interfaces:**
- Produces:
  - `ledger_sync.run_scan(vault, log=print) -> dict`、`ledger_sync.run_reconcile(vault, log=print) -> dict`、`ledger_sync.run_integrity(vault, log=print) -> dict` — 各ジョブの入口。何を追記し何を保留にしたかを `log(...)` で1行ずつ出す(受け入れ条件「実行結果が確認できる」)。変化があったときだけ `logs/` に残すのは runner 側(`save_log`)で行う。
  - CLI: `python3 scripts/ledger_sync.py {scan|reconcile|integrity} [--vault パス] [--dry-run]`(`--dry-run` は何も書かず予定だけ表示)。
  - `runner.ledger_scan_task()`(3分ごと)、`runner.ledger_reconcile_task()`(毎日 08:30)、`runner.ledger_integrity_task()`(毎日 08:40)。保管庫未設定なら `⏭️` でスキップ、例外は `_report_failure` へ(`notion_import_task` と同じ形)。
  - 週次タスクの着手宣言: 既存の週次タスク(月・火・金・日のワイン系)の本体を `ledger_sync.work_declared(vault.vault_path(), "ai-org", "<タスク名>")` で包む。`DEFAULT_VAULT` を使っている3スクリプトは `vault.vault_path()` を優先し、無ければ従来の既定値。

- [ ] **Step 1: 失敗するテストを書く**:
  - `test_ledger_scan_task_skips_without_vault`(`WINE_VAULT_PATH` なしで例外も `_report_failure` も呼ばれない)。
  - `test_ledger_tasks_report_failure_instead_of_raising`(`run_scan` を例外にして `_report_failure` が呼ばれる)。
  - `test_schedule_registers_ledger_jobs`(既存の schedule 登録テストの流儀で、3分ごと・08:30・08:40 の登録を確認)。
  - `test_weekly_task_declares_and_clears_in_progress`(テスト用に `WINE_VAULT_PATH` を tmp に向け、`monday_task` 実行後に `02_進行中.md` に行が残らない。タスク本体のエージェント呼び出しは既存テストと同じくモックする)。
  - `test_weekly_task_still_runs_when_vault_unwritable`(保管庫が読み取り専用でもタスクが完了する)。
  - `test_cli_dry_run_writes_nothing`。
- [ ] **Step 2: 失敗を確認** — `python3 -m pytest tests/test_runner.py tests/test_ledger_sync.py -v`。
- [ ] **Step 3: 実装** — `run_*` と CLI、runner のタスクと `schedule` 登録、週次タスクのラッパー、`DEFAULT_VAULT` の差し替え。
- [ ] **Step 4: ドキュメント** — `CLAUDE.md` の週次スケジュール表に3ジョブ(3分ごと/毎日08:30/08:40)を足し、「台帳リアルタイム同期」節(未確認キューの見方、`--dry-run`、初回は基準記録のみであること、iCloud 同期下でのふるまい)を追加。パス情報は書かない。
- [ ] **Step 5: 全テスト** — `python3 -m pytest tests/ -v` → 全PASS。
- [ ] **Step 6: 実環境での動作確認(書き込みなし)** — `python3 scripts/ledger_sync.py scan --dry-run`、`reconcile --dry-run`、`integrity --dry-run` を実行し、出力を確認。基準記録・台帳・キューへの実書き込みは、HIRO の了承を得てから行う。
- [ ] **Step 7: コミット** — `git commit -m "feat: 台帳同期ジョブをrunnerに組み込み、週次タスクの着手宣言を追加する"`。push はしない。

---

## 自己レビュー

- **要件の網羅**: 依頼の1(検知→Task 3)、2(投稿状況→Task 4)、3(着手宣言とロック→Task 1・2・6)、4(整合チェック→Task 5)、受け入れ条件の4点(数分以内に1行増える=3分ポーリング、自動で投稿済み、同時更新で壊れない=Task 1・2の並行テスト、実行結果の確認=Task 6の `log` と CLI)に対応するタスクがある。
- **計画者の判断(HIRO確認用)**: ①別デーモンではなく runner のポーリング(3分)、②ロックファイルを保管庫の外に置く、③初回は基準記録のみで既存ファイルを洪水登録しない、④投稿照合は「語の一致率0.6以上かつ唯一の候補」のときだけ自動更新、⑤整合チェックと投稿照合の結果は `05_未確認キュー.md` に出す。
- **型の整合**: `queue_add`、`update_row_status`、`all_rows`、`PENDING_WORDS` は定義したタスクの名前のまま後続が使う。
- **範囲外**: Claude アプリのプロジェクト指示の場所の修正(HIROの操作)、`launchagent_start.sh` が古いパス(`~/Desktop/ai-org`)を指している点(実際の LaunchAgent plist は `~/ai-org` を指している)は今回触らない。
