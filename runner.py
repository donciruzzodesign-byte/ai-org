import contextlib
import os
import schedule
import time
from datetime import datetime, timedelta
import anthropic
from tools import (
    TOOL_DEFINITIONS, execute_tool, save_to_notion, notion_find_wip,
    notion_read_page, notion_append_to_page, _infer_category,
    notion_recent_themes, extract_theme,
    list_reference_post_files, archive_reference_posts,
)
from tools_video import VIDEO_TOOL_DEFINITIONS, VIDEO_TOOL_DEFINITIONS_FREE, execute_video_tool, consume_paid_video_flag
from tools_express import generate_weekly_assets, parse_creator_metadata
from tools_instagram import sync_instagram_insights
import vault
from scripts import org_status, retry_failed

_RETRY_DELAYS = [15, 30, 60]
_NON_RETRYABLE_STATUS_CODES = {400, 401, 403, 404, 422}


def _is_retryable(e: Exception) -> bool:
    """接続エラー・タイムアウトは常にリトライ対象。APIStatusErrorは429/5xx（529のOverloaded含む）のみ対象、
    400/401/403/404/422等のクライアントエラーはリトライしても無駄なので対象外。"""
    if isinstance(e, anthropic.APIConnectionError):
        return True
    if isinstance(e, anthropic.APIStatusError):
        return e.status_code not in _NON_RETRYABLE_STATUS_CODES
    return False


def _with_retry(fn, label):
    """接続エラー・タイムアウト・レート制限・5xx（Overloaded含む）時に最大3回リトライしてから再送出。

    クラッシュ防止のため呼び出し元でも except する。
    """
    for attempt, delay in enumerate(_RETRY_DELAYS, start=1):
        try:
            return fn()
        except Exception as e:
            if not _is_retryable(e):
                raise
            print(f"  ⚠️ {label} エラー（{type(e).__name__}, {attempt}/{len(_RETRY_DELAYS)}回目）。{delay}秒後にリトライ...")
            time.sleep(delay)
    try:
        return fn()
    except Exception as e:
        if not _is_retryable(e):
            raise
        print(f"  ❌ {label} エラー（{type(e).__name__}）。リトライ上限に達しました。")
        raise

def _load_env():
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(env_path):
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, _, value = line.partition("=")
                    os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

_load_env()
client = anthropic.Anthropic()
MODEL = "claude-sonnet-5"


def load_agent(name: str) -> str:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agents", f"{name}.txt")
    with open(path, encoding="utf-8") as f:
        return f.read()


def save_log(content: str, label: str):
    now = datetime.now()
    log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", now.strftime("%Y-%m"))
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, now.strftime("%Y-%m-%d") + ".txt")
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"\n=== {label} ({now.strftime('%H:%M')}) ===\n")
        f.write(content)
        f.write("\n")


def _report_failure(label: str, error: Exception):
    """タスク失敗時に、標準出力だけでなくローカルログとNotionにも記録を残す。

    標準出力はバッファリングされて見えなくなることがあるため、失敗自体が
    どこにも残らないのを防ぐ目的。
    """
    print(f"  ❌ {label} 失敗: {error}")
    now = datetime.now()
    error_text = f"{label} が失敗しました。\n\nエラー内容:\n{error}"
    save_log(f"[失敗]\n{error_text}", label)
    try:
        notion_result = save_to_notion(
            f"{label}（失敗） ({now.strftime('%Y-%m-%d')})", error_text, status="要確認",
        )
        print(f"   📝 Notion（失敗記録）: {notion_result}")
    except Exception as notion_error:
        print(f"   ⚠️ 失敗記録のNotion保存にも失敗: {notion_error}")


def _wip_page_id_for_label(find_output: str, label: str) -> str:
    """途中一覧から、タイトルが同じタスク(label)で始まるページのIDを返す。無ければ空文字。"""
    for line in find_output.splitlines():
        line = line.strip()
        if not line.startswith("- "):
            continue
        parts = line[2:].split("|")
        if len(parts) >= 3:
            pid = parts[0].strip()
            title = parts[2].strip()
            if title.startswith(label):
                return pid
    return ""


def run_agent(agent_name: str, prompt: str, label: str, max_continuations: int = 3) -> str:
    """ワインのタスクは台帳(02_進行中.md)に着手宣言し、終了時に消す。保管庫がなくても動く。"""
    from scripts import ledger_sync
    wine_vault = vault.vault_path() if _infer_category(label, prompt) == "ワイン" else None
    with org_status.running(agent_name, label), ledger_sync.work_declared(wine_vault, "ai-org", label):
        return _run_agent(agent_name, prompt, label, max_continuations)


def _run_agent(agent_name: str, prompt: str, label: str, max_continuations: int = 3) -> str:
    system = load_agent(agent_name)

    # 途中の制作物があれば読み込み、続きから書かせる（ワイン/コーヒーのみ対象）
    resume_page_id = ""
    category = _infer_category(label, prompt)
    if category in ("ワイン", "コーヒー"):
        find_out = notion_find_wip(category)
        candidate_id = _wip_page_id_for_label(find_out, label)
        if candidate_id:
            existing = notion_read_page(candidate_id)
            if existing and not existing.endswith("スキップ") and not existing.startswith("Notion読み取りエラー"):
                resume_page_id = candidate_id
                prompt = (
                    prompt
                    + "\n\n【前回の途中原稿】以下は前回、途中まで作成した内容です。"
                    + "繰り返さず、この続きから書いて全体を完成させてください:\n\n"
                    + existing
                )

        if not resume_page_id:
            recent_themes = notion_recent_themes(category)
            if recent_themes:
                prompt = (
                    prompt
                    + "\n\n【重複回避】直近の制作物テーマ一覧です。"
                    + "同じ産地・品種・切り口・商品の重複を避けて新しい提案をしてください:\n"
                    + recent_themes
                )
            if category == "ワイン":
                ledger = vault.ledger_summary(vault.vault_path())
                if ledger:
                    prompt = (
                        prompt
                        + "\n\n【台帳】保管庫に記録済みの直近のテーマです。"
                        + "切り口が近いものを避けてください:\n"
                        + ledger
                    )

    messages = [{"role": "user", "content": prompt}]
    accumulated = ""
    continuations = 0
    truncated = False

    def _create_message():
        with client.messages.stream(
            model=MODEL,
            max_tokens=32000,
            system=system,
            tools=TOOL_DEFINITIONS,
            messages=messages,
        ) as stream:
            return stream.get_final_message()

    while True:
        response = _with_retry(_create_message, label)

        if response.stop_reason == "tool_use":
            messages.append({"role": "assistant", "content": response.content})
            tool_results = []
            for block in response.content:
                if block.type == "tool_use":
                    print(f"  🔍 {label} ツール実行: {block.name}({str(list(block.input.values())[0])[:40] if block.input else ''}...)")
                    try:
                        result = execute_tool(block.name, block.input)
                    except Exception as e:
                        result = f"ツール実行エラー（{block.name}）: {e}"
                        print(f"  ⚠️ {result}")
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": result,
                    })
            messages.append({"role": "user", "content": tool_results})
            continue

        segment = "".join(b.text for b in response.content if hasattr(b, "text"))
        accumulated += segment

        if response.stop_reason == "max_tokens" and continuations < max_continuations:
            messages.append({"role": "assistant", "content": response.content})
            messages.append({
                "role": "user",
                "content": "文字数上限で途中で切れました。前の文章の続きから、繰り返さずに最後まで書き続けてください。",
            })
            continuations += 1
            continue

        if response.stop_reason == "max_tokens":
            truncated = True
        break

    final_text = accumulated
    save_log(final_text, label)
    now = datetime.now()
    status = "途中" if truncated else "要確認"
    print(f"\n{'⚠️ 途中保存' if truncated else '✅'} {label} 完了（{status}）")

    theme = extract_theme(final_text) if category in ("ワイン", "コーヒー") else ""
    if resume_page_id:
        notion_result = notion_append_to_page(resume_page_id, final_text, status=status, theme=theme)
    else:
        notion_result = save_to_notion(f"{label} ({now.strftime('%Y-%m-%d')})", final_text, status=status, theme=theme)
    print(f"   📝 Notion: {notion_result}")
    if category == "ワイン" and theme:
        vault.append_row(vault.vault_path(), "投稿テーマ.md",
                         [label, "週次", theme, now.strftime("%Y-%m-%d"), "Notion", status])
        if vault.vault_path():
            try:
                from scripts.build_wine_graph import build as build_wine_graph
                build_wine_graph(vault.vault_path())
            except Exception as e:  # グラフ更新の失敗で週次実行を止めない
                print(f"   ⚠️ グラフ更新に失敗: {e}")
    return final_text


_context_date = None  # やり直し中は、失敗した日のログを文脈にする


def _read_todays_log() -> str:
    now = _context_date or datetime.now()
    log_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "logs", now.strftime("%Y-%m"), now.strftime("%Y-%m-%d") + ".txt"
    )
    try:
        with open(log_path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def _reference_posts_note(category: str) -> str:
    """reference_posts/{category}/ に画像があれば、marketerへの参考投稿の案内文を返す（なければ空文字）。"""
    files = list_reference_post_files(category)
    if not files:
        return ""
    return (
        f"\n\n【参考投稿】reference_posts/{category}/ に人気投稿のスクリーンショットが{len(files)}件あります。"
        f"scan_reference_posts ツール（category='{category}'）で分析し、"
        "フック・キャプション構成・ビジュアルスタイル・CTAの工夫を今週の投稿文に取り入れてください。"
    )


def _write_note_article(text: str, output_dir: str) -> str:
    """note記事原稿を output_dir/note_article.md に保存し、パスを返す。"""
    os.makedirs(output_dir, exist_ok=True)
    path = os.path.join(output_dir, "note_article.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def monday_task():
    try:
        run_agent(
            "sommelier",
            "今週のコンテンツテーマを1つ提案してください。イタリアワインに関連するテーマで、ターゲット（30〜50代女性、ソムリエ志望）に刺さるものを選んでください。品種・産地・季節・ペアリングの観点から提案してください。",
            "月曜：今週テーマ決定",
        )
    except Exception as e:
        _report_failure("月曜：今週テーマ決定", e)


def tuesday_task():
    try:
        context = _read_todays_log()
        prompt = (
            f"以下の今週のテーマで10分動画の台本を作成してください。\n\n{context}\n\n"
            "テーマ情報がない場合は「イタリアワインの基本：品種と産地の覚え方」で作成してください。"
            "オープニング（1分）・本編（7〜8分）・まとめとCTA（1〜2分）の構成で、話し言葉で書いてください。"
        )
        run_agent("creator", prompt, "火曜：動画台本作成")
    except Exception as e:
        _report_failure("火曜：動画台本作成", e)


def instagram_insights_task():
    try:
        access_token = os.environ.get("META_ACCESS_TOKEN")
        ig_user_id = os.environ.get("META_IG_USER_ID")
        service_account_json_path = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
        sheet_id = os.environ.get("INSTAGRAM_SHEET_ID")
        if not all([access_token, ig_user_id, service_account_json_path, sheet_id]):
            print("  ⏭️ Instagram Insights同期: 環境変数未設定のためスキップ")
            return
        since_date = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        with org_status.running("sync", "Instagram Insights同期"):
            summary = sync_instagram_insights(ig_user_id, access_token, sheet_id, service_account_json_path, since_date)
        print(f"  📊 Instagram Insights同期: {summary}")
    except Exception as e:
        _report_failure("Instagram Insights同期", e)


def notion_import_task():
    """Notionの制作物をObsidian保管庫へ差分取り込みする。保管庫が未設定ならスキップ。"""
    try:
        vault_dir = vault.vault_path()
        if not vault_dir:
            print("  ⏭️ Notion取り込み: WINE_VAULT_PATH 未設定のためスキップ")
            return
        from scripts.import_notion_to_vault import sync
        with org_status.running("sync", "Notion→Obsidian取り込み"):
            print(f"  📥 Notion取り込み: {sync(vault_dir, lambda m: print('   ' + m))}")
    except Exception as e:
        _report_failure("Notion→Obsidian取り込み", e)


def _vault_readable(vault_dir: str) -> bool:
    """macOSの権限がないと、フォルダはあるのに中身が読めない。"""
    try:
        os.listdir(vault_dir)
        return True
    except OSError:
        return False


def retry_failed_tasks():
    """直近7日の失敗を1回だけやり直す。やり直しも失敗した場合は、それ以上繰り返さない。"""
    global _context_date
    root = os.path.dirname(os.path.abspath(__file__))
    logs, state = os.path.join(root, "logs"), os.path.join(root, "logs", "retried.json")
    try:
        for label, func_name, date, key in retry_failed.pending(logs, state, datetime.now()):
            vault_dir = vault.vault_path()
            if func_name == "notion_import_task" and vault_dir and not _vault_readable(vault_dir):
                continue  # 権限が直るまで、やり直しの1回を使わない
            print(f"  🔁 やり直し: {label}（{date}の失敗）")
            retry_failed.mark(state, key)  # 先に記録: 途中で落ちても繰り返さない
            _context_date = datetime.strptime(date, "%Y-%m-%d")
            try:
                globals()[func_name]()
            finally:
                _context_date = None
            for again in retry_failed.pending(logs, state, datetime.now()):
                if again[0] == label:
                    retry_failed.mark(state, again[3])
    except Exception as e:  # やり直しの不具合でスケジューラーを止めない
        print(f"  ⚠️ やり直し処理に失敗: {e}")


def _ledger_job(label: str, fn_name: str):
    """台帳同期ジョブの共通部分。保管庫が未設定ならスキップ、例外は失敗記録へ。"""
    try:
        vault_dir = vault.vault_path()
        if not vault_dir:
            print(f"  ⏭️ {label}: WINE_VAULT_PATH 未設定のためスキップ")
            return
        if not _vault_readable(vault_dir):  # 組織図を赤くする(3分ごとなのでNotionには書かない)
            with contextlib.suppress(PermissionError), org_status.running("ledger", label):
                raise PermissionError("ワイン台帳を読めません(Macのフルディスクアクセス未設定)")
            return
        from scripts import ledger_sync
        lines = []
        with org_status.running("ledger", label):
            getattr(ledger_sync, fn_name)(vault_dir, log=lines.append)
        notable = [l for l in lines if not l.startswith("同期待ち") and "0件 / 保存先未確認0件 / 状況古い0件" not in l]
        if notable:  # 3分ごとの空振りでログを埋めない
            print(f"  📒 {label}:\n" + "\n".join("   " + l for l in notable))
            save_log("\n".join(notable), label)
    except Exception as e:
        _report_failure(label, e)


def review_wine_task():
    """ワイン生成物の自動確認。明らかな誤りだけ直し、要相談は報告する。失敗しても週次は止めない。"""
    try:
        from scripts import review_wine
        review_wine.run(apply=True)
    except Exception as e:
        _report_failure("ワイン自動確認", e)


def ledger_scan_task():
    _ledger_job("台帳:新規ファイル検知", "run_scan")


def ledger_reconcile_task():
    _ledger_job("台帳:投稿状況の照合", "run_reconcile")


def ledger_integrity_task():
    _ledger_job("台帳:整合チェック", "run_integrity")


def wednesday_task():
    try:
        message = "台本が完成しました。Notion で確認してください。収録は明日（木曜）の予定です。"
        save_log(message, "水曜：レビュー通知")
        print(f"\n📋 レビュー依頼：Notion ページを確認してください。")
    except Exception as e:
        _report_failure("水曜：レビュー通知", e)


def friday_task():
    try:
        context = _read_todays_log()
        prompt = (
            f"以下の今週のテーマでSNSコンテンツを作成してください。\n\n{context}\n\n"
            "①Instagram カルーセル投稿文（3枚分）"
            "②Instagramキャプション（note誘導リンク付き）"
            "③アフィリエイト商品リスト（楽天・Amazon想定、3点）"
            "をそれぞれ作成してください。"
        ) + _reference_posts_note("wine")
        run_agent("marketer", prompt, "金曜：SNS投稿文＋商品リスト")
        print(f"  📦 {archive_reference_posts('wine')}")
    except Exception as e:
        _report_failure("金曜：SNS投稿文＋商品リスト", e)


def sunday_task():
    try:
        run_agent(
            "marketer",
            "今週のSNS投稿（Instagram・YouTube）の反応を分析するレポートテンプレートを作成してください。"
            "確認すべき指標（リーチ・いいね・保存・フォロワー増加など）と来週への改善提案フォーマットを含めてください。",
            "日曜：反応分析レポート",
        )
    except Exception as e:
        _report_failure("日曜：反応分析レポート", e)


def regional_wines_task():
    try:
        _regional_wines_task_inner()
    except Exception as e:
        _report_failure("月曜：州別おすすめワイン紹介", e)


def _regional_wines_task_inner():
    context = _read_todays_log()
    prompt = (
        f"以下の今週のテーマ・産地情報を参考にしながら、今週取り上げるイタリアの州を1つ選び、"
        "その州のおすすめワインを以下の形式で紹介してください。\n\n"
        f"{context}\n\n"
        "【出力形式】\n"
        "## 今週の州：〇〇州（イタリア語名）\n\n"
        "### 泡（スパークリング）\n"
        "- ワイン名：\n- 品種：\n- 特徴：\n- おすすめペアリング：\n\n"
        "### 白ワイン\n"
        "- ワイン名：\n- 品種：\n- 特徴：\n- おすすめペアリング：\n\n"
        "### 赤ワイン\n"
        "- ワイン名：\n- 品種：\n- 特徴：\n- おすすめペアリング：\n\n"
        "【ルール】\n"
        "- 泡のないシチリアなど一部の州は、泡の代わりに白か赤のどちらかを1本追加して合計3本にしてください\n"
        "- 各ワインはソムリエ試験の頻出銘柄・品種を優先してください\n"
        "- 30〜50代女性・ソムリエ志望者にわかりやすい言葉で書いてください\n"
        "- Instagram投稿やnote記事にそのまま使えるレベルで仕上げてください"
    )
    run_agent("sommelier", prompt, "月曜：州別おすすめワイン紹介")


def collab_task(theme: str):
    """ソムリエが深堀り → クリエイターが台本＋スライドに変換する連携タスク。app.py から手動で呼び出す。"""
    try:
        sommelier_output = run_agent(
            "sommelier",
            f"以下のテーマについて、動画コンテンツに使える詳細な専門知識をまとめてください。\n\nテーマ：{theme}\n\n"
            "品種・産地・製法・ペアリング・ソムリエ試験ポイントを網羅し、クリエイターが台本を書きやすいよう構造化してください。",
            f"連携：ソムリエ調査（{theme}）",
        )
        run_agent(
            "creator",
            f"以下のソムリエによる専門知識をもとに、10分動画の台本とスライド構成を作成してください。\n\n{sommelier_output}",
            f"連携：クリエイター台本＋スライド（{theme}）",
        )
    except Exception as e:
        _report_failure("連携タスク", e)


def run_video_agent(script_text: str, topic: str, output_dir: str, allow_paid_video: bool = False) -> str:
    system = load_agent("video")
    if not allow_paid_video:
        system += "\n\n## 今回の制約\n今回は`generate_scene_video`は使用できません。ステップ3.5はスキップし、全シーンで`fetch_broll`を使い、timelineに`ai_video`を設定しないこと。"
    prompt = f"出力先ディレクトリ: {output_dir}\n\nトピック: {topic}\n\n台本：\n{script_text}"
    messages = [{"role": "user", "content": prompt}]
    tools = VIDEO_TOOL_DEFINITIONS if allow_paid_video else VIDEO_TOOL_DEFINITIONS_FREE
    print(f"  🎬 Higgsfield: {'許可（ワンショット消費）' if allow_paid_video else '無効（デフォルト）'}")

    while True:
        response = _with_retry(
            lambda: client.messages.create(
                model=MODEL,
                max_tokens=16000,
                system=system,
                tools=tools,
                messages=messages,
            ),
            f"video-{topic}",
        )

        if response.stop_reason == "tool_use":
            messages.append({"role": "assistant", "content": response.content})
            tool_results = []
            for block in response.content:
                if block.type == "tool_use":
                    print(f"  🎬 動画エージェント: {block.name}")
                    result = execute_video_tool(block.name, block.input)
                    print(f"     → {result}")
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": result,
                    })
            messages.append({"role": "user", "content": tool_results})
        else:
            final_text = next((b.text for b in response.content if hasattr(b, "text")), "")
            save_log(final_text, f"video-{topic}")
            print(f"\n✅ 動画素材生成完了: {output_dir}")
            return final_text


def tuesday_video_task():
    try:
        script = _read_todays_log()
        date_str = datetime.now().strftime("%Y-%m-%d")
        output_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output", f"{date_str}-wine")
        allow_paid_video = consume_paid_video_flag()
        with org_status.running("video", "火曜：ワイン動画素材生成"):
            run_video_agent(script, "イタリアワイン", output_dir, allow_paid_video=allow_paid_video)
    except Exception as e:
        _report_failure("火曜：ワイン動画素材生成", e)


def coffee_tuesday_video_task():
    try:
        script = _read_todays_log()
        date_str = datetime.now().strftime("%Y-%m-%d")
        output_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output", f"{date_str}-coffee")
        allow_paid_video = consume_paid_video_flag()
        with org_status.running("video", "火曜：コーヒー動画素材生成"):
            run_video_agent(script, "イタリアコーヒー", output_dir, allow_paid_video=allow_paid_video)
    except Exception as e:
        _report_failure("火曜：コーヒー動画素材生成", e)


def tuesday_express_task():
    try:
        script = _read_todays_log()
        meta = parse_creator_metadata(script)
        if not meta:
            print("  ⚠️ Express: メタデータが見つかりませんでした。スキップします。")
            return
        date_str = datetime.now().strftime("%Y-%m-%d")
        with org_status.running("express", "火曜：Express素材生成"):
            results = generate_weekly_assets(
                title=meta["title"],
                subtitle=meta["subtitle"],
                date_str=date_str,
                theme=meta["theme"],
            )
        for r in results:
            print(f"  🎨 {r}")
        save_log("\n".join(results), "火曜：Express素材生成（ワイン）")
    except Exception as e:
        _report_failure("火曜：Express素材生成", e)


def coffee_tuesday_express_task():
    try:
        script = _read_todays_log()
        meta = parse_creator_metadata(script)
        if not meta:
            print("  ⚠️ Express: メタデータが見つかりませんでした。スキップします。")
            return
        date_str = datetime.now().strftime("%Y-%m-%d")
        with org_status.running("express", "火曜：Express素材生成"):
            results = generate_weekly_assets(
                title=meta["title"],
                subtitle=meta["subtitle"],
                date_str=date_str,
                theme=meta["theme"],
            )
        for r in results:
            print(f"  🎨 {r}")
        save_log("\n".join(results), "火曜：Express素材生成（コーヒー）")
    except Exception as e:
        _report_failure("火曜：コーヒーExpress素材生成", e)


def coffee_monday_task():
    try:
        run_agent(
            "barista",
            "今週のコーヒーコンテンツテーマを1つ提案してください。イタリアコーヒーに関連するテーマで、"
            "ターゲット（30〜50代女性、コーヒー文化・ワインに興味がある方）に刺さるものを選んでください。"
            "産地・抽出方法・バール文化・季節・ペアリングの観点から提案してください。",
            "月曜：コーヒーテーマ決定",
        )
    except Exception as e:
        _report_failure("月曜：コーヒーテーマ決定", e)


def coffee_regional_task():
    try:
        context = _read_todays_log()
        prompt = (
            f"以下の今週のコーヒーテーマを参考にしながら、今週取り上げるイタリアの地域・都市を1つ選び、"
            "その地域のコーヒー文化を以下の形式で紹介してください。\n\n"
            f"{context}\n\n"
            "【出力形式】\n"
            "## 今週の地域：〇〇（イタリア語名）\n\n"
            "### エスプレッソ\n"
            "- ブレンド/豆名：\n- 産地/ロースター：\n- 特徴：\n- おすすめペアリング：\n\n"
            "### フィルターコーヒー（またはモカ）\n"
            "- 豆名：\n- 産地：\n- 特徴：\n- おすすめペアリング：\n\n"
            "### 食とのペアリング\n"
            "- 定番の組み合わせ：\n- ペアリングのポイント：\n\n"
            "【ルール】\n"
            "- 各地域のバール文化・エピソードを必ず1つ添えてください\n"
            "- IIAC鑑定基準（アロマ・苦味・酸味・ボディ）に触れてください\n"
            "- 30〜50代女性・コーヒー初中級者にわかりやすい言葉で書いてください\n"
            "- Instagram投稿やnote記事にそのまま使えるレベルで仕上げてください"
        )
        run_agent("barista", prompt, "月曜：地域別コーヒー紹介")
    except Exception as e:
        _report_failure("月曜：地域別コーヒー紹介", e)


def coffee_tuesday_task():
    try:
        context = _read_todays_log()
        prompt = (
            f"以下の今週のコーヒーテーマで10分動画の台本を作成してください。\n\n{context}\n\n"
            "テーマ情報がない場合は「イタリアコーヒーの基本：エスプレッソ文化とバールの楽しみ方」で作成してください。"
            "オープニング（1分）・本編（7〜8分）・まとめとCTA（1〜2分）の構成で、話し言葉で書いてください。"
        )
        run_agent("creator", prompt, "火曜：コーヒー動画台本作成")
    except Exception as e:
        _report_failure("火曜：コーヒー動画台本作成", e)


def coffee_friday_task():
    try:
        context = _read_todays_log()
        prompt = (
            f"以下の今週のコーヒーテーマでSNSコンテンツを作成してください。\n\n{context}\n\n"
            "①Instagram カルーセル投稿文（3枚分）"
            "②Instagramキャプション（note誘導リンク付き）"
            "③アフィリエイト商品リスト（楽天・Amazon想定、コーヒー豆・器具3点）"
            "をそれぞれ作成してください。"
        ) + _reference_posts_note("coffee")
        run_agent("marketer", prompt, "金曜：コーヒーSNS投稿文＋商品リスト")
        print(f"  📦 {archive_reference_posts('coffee')}")
    except Exception as e:
        _report_failure("金曜：コーヒーSNS投稿文＋商品リスト", e)


def _note_article_prompt(context: str, drink_label: str, fallback_theme: str) -> str:
    return (
        f"以下は今週の{drink_label}コンテンツのログ（テーマ提案・動画台本など）です。\n\n"
        f"{context}\n\n"
        f"上記の動画台本をもとに、動画を見なくても単体の読み物として成立する note 記事を作成してください。"
        f"台本がない場合はテーマ情報から作成し、テーマ情報もない場合は「{fallback_theme}」で作成してください。\n\n"
        "【読者】30〜50代女性。話し言葉の台本を、noteにふさわしい丁寧な書き言葉に整えてください。\n\n"
        "【出力形式】以下の4セクションをこの順で、Markdownで出力してください。\n"
        "## 投稿メモ\n"
        "- 見出し画像: images/scene_01.png を使用\n"
        "- 推奨公開日: 土曜（動画公開と同日）\n\n"
        "## タイトル案\n"
        "noteの検索・おすすめ面を意識したタイトルを3案\n\n"
        "## 本文\n"
        "2,000〜3,000字。## 見出しで区切り、リード → 本編 → まとめ → YouTube動画への誘導CTA の構成\n\n"
        "## ハッシュタグ\n"
        "note用ハッシュタグを5〜8個"
    )


def tuesday_note_task():
    try:
        context = _read_todays_log()
        prompt = _note_article_prompt(context, "ワイン", "イタリアワインの基本：品種と産地の覚え方")
        article = run_agent("creator", prompt, "火曜：note記事作成（ワイン）")
        date_str = datetime.now().strftime("%Y-%m-%d")
        output_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output", f"{date_str}-wine")
        path = _write_note_article(article, output_dir)
        print(f"  📝 note記事保存: {path}")
    except Exception as e:
        _report_failure("火曜：note記事作成（ワイン）", e)


def coffee_tuesday_note_task():
    try:
        context = _read_todays_log()
        prompt = _note_article_prompt(context, "コーヒー", "イタリアコーヒーの基本：エスプレッソ文化とバールの楽しみ方")
        article = run_agent("creator", prompt, "火曜：note記事作成（コーヒー）")
        date_str = datetime.now().strftime("%Y-%m-%d")
        output_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output", f"{date_str}-coffee")
        path = _write_note_article(article, output_dir)
        print(f"  📝 note記事保存: {path}")
    except Exception as e:
        _report_failure("火曜：note記事作成（コーヒー）", e)


def register_schedules(coffee_enabled: bool = False, video_enabled: bool = False) -> None:
    """週次タスクを登録する。コーヒー全般と動画素材生成は既定で停止（環境変数で再開）。"""
    schedule.every().monday.at("09:00").do(monday_task)
    schedule.every().monday.at("09:30").do(regional_wines_task)
    schedule.every().tuesday.at("09:00").do(tuesday_task)
    schedule.every().wednesday.at("08:45").do(instagram_insights_task)
    schedule.every().wednesday.at("09:00").do(wednesday_task)
    schedule.every().friday.at("09:00").do(friday_task)
    schedule.every().sunday.at("20:00").do(sunday_task)
    schedule.every().sunday.at("21:00").do(notion_import_task)
    schedule.every(3).minutes.do(ledger_scan_task)
    schedule.every().day.at("08:30").do(ledger_reconcile_task)
    schedule.every().day.at("08:40").do(ledger_integrity_task)
    schedule.every().tuesday.at("09:30").do(tuesday_express_task)
    schedule.every().tuesday.at("13:00").do(tuesday_note_task)
    for day, at in ((schedule.every().monday, "11:00"), (schedule.every().tuesday, "14:00"),
                    (schedule.every().friday, "11:00")):
        day.at(at).do(review_wine_task)
    if video_enabled:
        schedule.every().tuesday.at("11:00").do(tuesday_video_task)
    if coffee_enabled:
        schedule.every().monday.at("10:00").do(coffee_monday_task)
        schedule.every().monday.at("10:30").do(coffee_regional_task)
        schedule.every().tuesday.at("10:00").do(coffee_tuesday_task)
        schedule.every().friday.at("10:00").do(coffee_friday_task)
        schedule.every().tuesday.at("10:30").do(coffee_tuesday_express_task)
        schedule.every().tuesday.at("13:30").do(coffee_tuesday_note_task)
        if video_enabled:
            schedule.every().tuesday.at("12:00").do(coffee_tuesday_video_task)


def main():
    coffee_enabled = os.environ.get("COFFEE_ENABLED") == "1"
    video_enabled = os.environ.get("VIDEO_ENABLED") == "1"
    register_schedules(coffee_enabled, video_enabled)

    print("=" * 50)
    print("AI組織 週次スケジューラー起動中")
    print("月09:00 テーマ決定 / 月09:30 州別ワイン紹介 / 火09:00 台本")
    print("水08:45 Instagram Insights同期 / 水09:00 レビュー通知 / 金09:00 SNS投稿文 / 日20:00 反応分析")
    print("火 09:30 ワインExpress素材 / 火 13:00 ワインnote記事 / 日21:00 NotionをObsidianへ取り込み")
    print("台帳: 3分ごと 新規ファイル検知 / 毎日08:30 投稿状況の照合 / 毎日08:40 整合チェック")
    print("火 11:00 ワイン動画素材: " + ("有効" if video_enabled else "停止中（VIDEO_ENABLED=1で再開）"))
    print("コーヒー全般: " + ("有効" if coffee_enabled else "停止中（AI会社へ移行。COFFEE_ENABLED=1で再開）"))
    print("停止するには Ctrl+C")
    print("=" * 50)

    retry_due = True  # 起動時と、スリープ復帰後(60秒の待機が10分以上かかった)にやり直す
    while True:
        org_status.heartbeat(schedule.jobs)
        schedule.run_pending()
        before = time.time()
        time.sleep(60)  # 起動直後・復帰直後はネットワークが未接続なことがあるので、待ってから
        if retry_due or time.time() - before > 600:
            retry_failed_tasks()
            retry_due = False


if __name__ == "__main__":
    main()
