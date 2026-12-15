from scripts import review_wine


def _block(i, *texts):
    return {"id": i, "type": "paragraph",
            "paragraph": {"rich_text": [{"plain_text": t, "text": {"content": t}, "annotations": {}} for t in texts]}}


def test_plan_fixes_applies_only_unique_single_run_matches():
    blocks = [_block("a", "バローロはトスカーナ州の", "ワインです"), _block("b", "キャンティもキャンティ")]
    fixes = [
        {"old": "トスカーナ州", "new": "ピエモンテ州", "reason": "r"},   # 一意 → 適用
        {"old": "キャンティ", "new": "Chianti", "reason": "r"},          # 2か所 → 要相談
        {"old": "ないもの", "new": "x", "reason": "r"},                  # 見つからない → 要相談
    ]
    todo, skipped = review_wine.plan_fixes(blocks, fixes)
    assert [f["old"] for _, _, f in todo] == ["トスカーナ州"]
    assert len(skipped) == 2
