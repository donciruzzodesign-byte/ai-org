# CUBOCCI STUDIO AI組織

週次ワイン・コーヒーコンテンツを自動生成するマルチエージェントシステム。
YouTube（16:9、10分）+ Instagram Reels（9:16）向けに素材一式を自動生成し、After Effects で最終仕上げを行うパイプライン。

## プロジェクト構成

- `runner.py` — 週次スケジューラー本体（schedule ライブラリで各曜日タスクを実行）
- `app.py` — 手動でCEOに指示するインタラクティブモード
- `tools.py` — エージェントが使うツール（web_search / search_papers / fetch_page / save_to_notion）
- `tools_video.py` — 動画素材生成ツール（generate_scene_image / fetch_broll / save_timeline / generate_ae_script）
- `agents/` — エージェントのシステムプロンプト（.txt）
- `.claude/agents/` — Claude Code 用エージェント定義（.md）
- `logs/` — 日次ログファイル（YYYY-MM-DD.txt）
- `output/YYYY-MM-DD-{wine|coffee}/` — 動画素材出力先
- `.env` — API キー（下記参照）

## 環境変数（.env）

```
ANTHROPIC_API_KEY=...       # 必須
NOTION_API_KEY=...          # 任意
NOTION_DATABASE_ID=...      # 任意（設定時は最上位の「コンテンツ生成物」DBにページ作成）
NOTION_PAGE_ID=...          # 任意（NOTION_DATABASE_ID 未設定時のフォールバック：子ページ作成）
OPENAI_API_KEY=...          # 画像生成（gpt-image-1）に必須
PEXELS_API_KEY=...          # B-roll動画取得に必須
ELEVENLABS_API_KEY=...      # ナレーション（現在は無効化中・有料プラン必要）
ELEVENLABS_VOICE_ID=...     # ElevenLabs ボイスID
HF_API_KEY=...               # 任意（Higgsfield AI動画クリップ生成に必須）
HF_API_SECRET=...            # 任意（同上）
WINE_VAULT_PATH=...         # 任意（ワイン台帳(Obsidian保管庫)のパス。未設定なら台帳なしで従来どおり動く）
COFFEE_ENABLED=1             # 任意（コーヒーの自動実行を再開する場合のみ。未設定＝停止）
VIDEO_ENABLED=1              # 任意（動画素材生成の自動実行を再開する場合のみ。未設定＝停止）
META_ACCESS_TOKEN=...        # 任意（Instagram Insights自動連携に必須）
META_IG_USER_ID=...          # 任意（同上）
GOOGLE_SERVICE_ACCOUNT_JSON=... # 任意（同上：Sheets書き込み用サービスアカウントキーのパス）
INSTAGRAM_SHEET_ID=...       # 任意（同上：対象スプレッドシートID）
```

## Notionステータスと続き生成

「コンテンツ生成物」DBの各ページに `ステータス`（`途中` / `要確認` / `完成`）を持たせる。

- エージェントは完成候補を `要確認` で保存する（`完成` はオーナーが最終確認して手動で付ける）。
- `max_tokens` で途中切れした生成は自動継続し、なお切れたら `途中` で保存され次回に続きが作られる。
- 週次エージェントは実行時、同カテゴリの `途中` ページがあれば本文を読み込み、続きから完成させて同じページへ反映する。
- Claude Code から手動で「この途中のやつを続けて」と頼めば、`notion_find_wip` / `notion_read_page` で該当ページを読み続きを作れる。
- 初回のみ `python3 scripts/notion_add_status.py` を実行して `ステータス` プロパティ追加と既存ページの自動仕分けを行う。

## 重複回避（テーマ管理）

「コンテンツ生成物」DBの各ページに `テーマ`（一言要約、20文字程度）を持たせる。

- エージェントが生成物を保存する際、本文からHaikuで一言テーマを自動抽出して保存する。
- 週次エージェント実行時、同カテゴリ（ワイン/コーヒー）の直近8件のテーマ一覧を参考情報としてプロンプトに渡し、産地・品種・切り口の重複を避けるよう促す。
- 初回のみ `python3 scripts/notion_add_theme.py` を実行して `テーマ` プロパティ追加と既存ページの遡及要約を行う。**次の月曜09:00の週次自動実行より前に必ず実行すること**：`テーマ` プロパティが存在しないと、月曜のページ作成がNotion APIの400エラーで失敗し、そのままサイレントに失敗する（例外は出ない）。その週のコンテンツはNotionに一切保存されず、ローカルの `logs/` にのみ残る。

## エージェント構成

| エージェント | 役割 |
|---|---|
| ceo | 全体指揮・タスク振り分け・最終レポート |
| sommelier | イタリアワイン専門知識・テーマ提案・監修 |
| creator | 動画台本・編集指示書作成 |
| marketer | Instagram投稿文・アフィリエイト・反応分析 |
| barista | イタリアコーヒー専門知識・テーマ提案・地域紹介 |
| video | 動画素材生成（画像・B-roll・タイムライン・AEスクリプト） |

## 週次スケジュール

| 曜日 | 時刻 | タスク | エージェント |
|------|------|--------|-------------|
| 月 | 09:00 | 今週テーマ決定 | sommelier |
| 月 | 09:30 | 州別おすすめワイン紹介 | sommelier |
| 月 | 10:00 | コーヒーテーマ決定（**停止中**・AI会社へ移行） | barista |
| 月 | 10:30 | 地域別コーヒー紹介（**停止中**） | barista |
| 火 | 09:00 | 動画台本作成 | creator |
| 火 | 10:00 | コーヒー動画台本作成（**停止中**） | creator |
| 火 | 11:00 | ワイン動画素材生成（画像・B-roll・AEスクリプト）（**停止中**・`VIDEO_ENABLED=1`で再開） | video |
| 火 | 12:00 | コーヒー動画素材生成（**停止中**） | video |
| 火 | 13:00 | ワインnote記事原稿生成 | creator |
| 火 | 13:30 | コーヒーnote記事原稿生成（**停止中**） | creator |
| 月・火・金 | 11:00・14:00・11:00 | ワイン生成物の自動確認（明らかな誤りだけ訂正、要相談は報告。`完成`は付けない） | —（`scripts/review_wine.py`） |
| 水 | 08:45 | Instagram Insights同期 | — |
| 水 | 09:00 | レビュー通知（手動確認） | — |
| 木 | — | AE で auto_edit.jsx 実行 → 仕上げ（オーナー手動） | — |
| 金 | 09:00 | SNS投稿文＋商品リスト | marketer |
| 金 | 10:00 | コーヒーSNS投稿文＋商品リスト（**停止中**） | marketer |
| 土 | — | 動画公開＋SNS投稿（オーナー手動） | — |
| 日 | 20:00 | 反応分析レポート | marketer |
| 日 | 21:00 | Notion（コンテンツ生成物・保管ファイル・ソムリエ学習ノート）→Obsidian保管庫へ差分取り込み | —（`scripts/import_notion_to_vault.py`） |
| 毎日 | 3分ごと | 台帳：新規ファイル・フォルダの検知 | —（`scripts/ledger_sync.py scan`） |
| 毎日 | 08:30 | 台帳：Instagram投稿の照合（未投稿→投稿済み） | —（`scripts/ledger_sync.py reconcile`） |
| 毎日 | 08:40 | 台帳：整合チェック | —（`scripts/ledger_sync.py integrity`） |

## 台帳のリアルタイム同期（`scripts/ledger_sync.py`）

`runner.py` が、ワイン台帳（`WINE_VAULT_PATH` の保管庫）を実態に合わせて自動更新する。保管庫が未設定・書き込み不可でも週次タスクは止まらない。

- **新規検知**：保管庫の `Claude outputs/` とデスクトップの保存フォルダを3分ごとに見る。シリーズ・講座の回・州・配布物と判定できたものは台帳へ登録、できないものは `05_未確認キュー.md`（追記専用）へ積む。**初回実行は既存の項目を「既知」と記録するだけ**で、台帳にもキューにも書かない。iCloud同期の途中（`.icloud` が残る・直近120秒以内に更新）のものは次回に回し、競合コピー（`… 2.md` など）はキューへ。
- **投稿状況**：Metaの投稿一覧と、名称の語・作成日で照合する。確信できる1件のときだけ使用状況を `投稿済み(日付 URL)` に更新し、あいまいなものはキューへ。`投稿テーマ.md` と `B-roll.md` は追記専用なので書き換えない。
- **着手宣言**：ワインの週次タスクは `02_進行中.md` に着手宣言し、終了時に消す（ファイルロックで同時書き込みに強い）。
- **整合チェック**：台帳の「場所」の実在、「保存先未確認」、古い使用状況をキューへ出す。
- **手動実行・確認**：`python3 scripts/ledger_sync.py {scan|reconcile|integrity} [--dry-run]`（`--dry-run` は何も書かず予定だけ表示）。実行結果は `logs/` と `logs/launchagent.log` に残る。

## 主要コマンド

```bash
# 手動でCEOに指示
python3 app.py

# 週次スケジューラー起動
python3 runner.py

# 動画パイプラインの手動テスト実行
python3 test_video_full.py

# Instagram Insightsをスプレッドシートに手動同期
python3 scripts/sync_instagram_insights.py

# ログ確認
cat logs/$(date +%Y-%m-%d).txt

# テスト実行
python3 -m pytest tests/ -v
```

📖 **Instagram Insights自動連携のセットアップ**: [`docs/instagram_insights_setup.md`](docs/instagram_insights_setup.md)

## 動画パイプライン（tools_video.py）

火曜日に自動実行。出力先: `output/YYYY-MM-DD-{wine|coffee}/`

| ファイル | 内容 |
|---|---|
| `images/scene_NN.png` | gpt-image-1 生成シーン画像（1536×1024） |
| `broll/broll_NN.mp4` | Pexels HD動画素材 |
| `timeline.json` | シーン構成データ |
| `edit_guide.md` | After Effects 編集手順 |
| `auto_edit.jsx` | AE自動配置スクリプト（File→Scripts→Run で実行） |
| `ai_video/scene_NN.mp4` | Higgsfield生成AI動画クリップ（任意、brollの代わりに使うシーンのみ） |
| `note_article.md` | note記事原稿（投稿メモ・タイトル案・本文・ハッシュタグ。水曜レビュー時に手動でnoteへコピペ） |

### Higgsfield AI動画生成の実行制御（ワンショット許可）
週次自動実行（火曜11:00ワイン／12:00コーヒー）では、`generate_scene_video`（Higgsfield課金API）はデフォルトで無効。使う回だけ事前に以下を実行する：

```bash
python3 scripts/enable_higgsfield_once.py
```

実行すると次回の自動動画生成1回分だけ有効になり、使用後は自動的にまた無効へ戻る（ワンショット）。ワイン・コーヒーは別々に消費されるため、同じ週に両方で使いたい場合はそれぞれの回の前に実行すること。Claude Codeでの`@video`エージェント利用（インタラクティブ）はこの制限の対象外。

### 手持ち写真の利用（任意）
`output/YYYY-MM-DD-{wine|coffee}/my_photos/` に写真を置くと、動画エージェントが実写を優先してシーンに配置する（`scan_photos` で解析 → `assign_photo` で配置）。写真がないシーンのみ AI 生成。`my_photos/` が空・無い場合は従来どおり全シーン AI 生成。

追加ツール: `analyze_image`（画像をClaude visionで解析）, `scan_photos`（my_photos一括解析）, `assign_photo`（写真をscene_NN.pngに正規化配置）, `generate_scene_image` の `reference_image`（参考画像で生成）。

📖 操作マニュアル（かんたん版）: [`docs/画像入力機能マニュアル.md`](docs/画像入力機能マニュアル.md)

## 参考投稿の分析（人気のInstagram投稿を取り入れる）

marketer・creatorエージェントは、人気投稿のスクリーンショットを見て「フック・キャプション構成・ビジュアルスタイル・CTA・人気の理由」を分析し、コンテンツ作成に取り入れることができる。

**標準参照アカウント**：Instagramの `@m.works1219` と `@domaine_veritas` を常時参考にするアカウントとして両エージェントの定義（`.claude/agents/marketer.md` / `agents/marketer.txt` / `.claude/agents/creator.md` / `agents/creator.txt`）に恒久指示として組み込み済み。これらのアカウントの投稿スクリーンショットが渡された場合は最優先で分析に反映し、渡されていない場合もフックの作り方・キャプション構成・世界観のあるビジュアル・CTAの出し方を目標水準として意識する。週次自動実行に反映させたい場合は、これらのアカウントの投稿スクリーンショットを `reference_posts/wine/`（または `coffee/`）に置いておくとよい。

- **対話利用（Claude Code）**：スクリーンショット画像のパスを `@marketer` / `@creator` に渡すだけでよい（Readツール＋Claudeのvisionでそのまま見える）。URLしかない場合は、先にClaude Codeのブラウザ操作機能（claude-in-chrome）でページを開いてスクリーンショットを撮ってからパスを渡す。
- **週次自動実行**：`reference_posts/wine/` `reference_posts/coffee/`（リポジトリ直下、Git管理外）にスクリーンショットを入れておくと、金曜のSNS投稿文作成タスクが `scan_reference_posts` ツールで自動解析して投稿文に反映する。使用済みのスクショは `reference_posts/{category}/archive/YYYY-MM-DD/` へ自動移動され、翌週以降は再利用されない。フォルダが空なら従来どおり動作する。

追加ツール: `analyze_image`（画像をClaude Visionで解析、汎用）, `scan_reference_posts`（reference_posts/{category}/ 一括解析）。

## Claude Code でのエージェント呼び出し方

.claude/agents/ に各エージェント定義があるため、Claude Code から直接呼び出し可能：
- `@sommelier` — ワイン知識・テーマ相談
- `@creator` — 台本・動画構成
- `@marketer` — SNS投稿文・マーケティング
- `@ceo` — 全体戦略・タスク調整
- `@barista` — コーヒー知識・テーマ相談・地域別コーヒー紹介
- `@video` — 動画素材生成（台本を渡すと素材一式＋AEスクリプトを出力）
## 稼働状況の組織図と失敗のやり直し

- `組織図を開く.command` または Dock の「AI組織図」で、エージェントの稼働状況を表示する（`scripts/org_dashboard.py`、127.0.0.1:8780）。
- `runner.py` は起動時とスリープ復帰時に、直近7日の失敗タスクを1回だけやり直す（`scripts/retry_failed.py`）。動画・コーヒー・台帳は対象外。
- ワイン台帳は「書類」フォルダにあるため、自動実行の Python にフルディスクアクセスが必要。
