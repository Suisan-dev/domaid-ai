"""要求の一覧の下書き（requirements_draft.py と CLI）。偽のモデルと架空の文書だけを使う。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from domaid_ai import cli, requirements, requirements_draft
from domaid_ai import corpus as corpus_module
from domaid_ai.corpus import Chunk, IngestRecord, Snapshot
from domaid_ai.llm import FakeModel

STORE_TEXT = (
    "診療録を保存するシステムは、保存した記録を利用者ごとに区別し、ほかの患者の記録と混ざらないようにする。"
)
SEND_TEXT = "外部のサービスへ診療情報を送信する場合は、送信先と送信する項目を文書で定める。"


def snapshot_of(corpus: Path) -> Snapshot:
    return corpus_module.load_snapshots(corpus)["synthetic-main"]


def item(chunk_id: str, text: str, **kw) -> dict:
    base = {
        "chunk_id": chunk_id,
        "text": text,
        "observation": None,
        "needed_fault": None,
        "confirm_by": None,
        "note": "理由",
    }
    return {**base, **kw}


def test_draft_keeps_only_verbatim_requirements_and_marks_them_unreviewed(corpus):
    snap = snapshot_of(corpus)
    cid = snap.chunks[0].id
    model = FakeModel(
        {
            "requirements": [
                item(cid, STORE_TEXT, observation="database_rows", needed_fault="relay_cut"),
                item(cid, SEND_TEXT, confirm_by="interview"),
                # 言い換えた文は断片の中にないので捨てる。
                item(cid, "利用者ごとに記録を分けること", observation="database_rows"),
                # 同じ文を2回挙げたら1件にする。
                item(cid, STORE_TEXT, observation="database_rows"),
            ]
        }
    )
    result = requirements_draft.draft("synthetic-main", snap, model, max_calls=5)
    reqs = result.data.requirements
    assert [r.text for r in reqs] == [STORE_TEXT, SEND_TEXT]
    assert [r.id for r in reqs] == ["r001", "r002"]
    assert all(r.reviewed is False for r in reqs)
    assert reqs[0].needed_fault == "relay_cut" and reqs[0].page == snap.chunks[0].page
    assert reqs[1].observation is None and reqs[1].confirm_by == "interview"
    assert result.data.sha256 == snap.record.sha256
    assert {d["reason"] for d in result.dropped} == {
        "断片の中にない文（言い換え・要約を含む）",
        "前の断片で取り出した要求と同じ文",
    }
    # モデルには、断片と domaid の観測の種類・故障の一覧を渡す。コードを読む確かめ方は観測の種類に入れない。
    payload = model.calls[0]["payload"]
    assert "relay_cut" in payload["faults"] and "code_inspection" not in payload["observations"]
    assert model.calls[0]["name"] == "requirements_draft"


@pytest.mark.parametrize(
    "entry, reason",
    [
        (lambda c: item("other:p1:0", STORE_TEXT, observation="database_rows"), "渡していない断片"),
        (lambda c: item(c, STORE_TEXT, observation="database_rows", confirm_by="code"), "どちらか一方"),
        (lambda c: item(c, STORE_TEXT), "どちらか一方"),
        (lambda c: item(c, STORE_TEXT, confirm_by="code", needed_fault="relay_cut"), "観測がないのに故障"),
        (lambda c: item(c, STORE_TEXT, observation="Database Rows"), "名前の形"),
        (lambda c: item(c, STORE_TEXT, observation="code_inspection"), "confirm_by: code"),
    ],
)
def test_malformed_items_are_dropped_with_a_reason(corpus, entry, reason):
    snap = snapshot_of(corpus)
    model = FakeModel({"requirements": [entry(snap.chunks[0].id)]})
    result = requirements_draft.draft("synthetic-main", snap, model, max_calls=5)
    assert result.data.requirements == []
    assert reason in result.dropped[0]["reason"]


def test_unlisted_observation_and_fault_names_are_kept_for_domaid_to_judge(corpus):
    # domaid の一覧にない観測・故障も、名前の形が正しければ残す（domaid が「基盤の外」に分ける）。
    snap = snapshot_of(corpus)
    model = FakeModel(
        {
            "requirements": [
                item(
                    snap.chunks[0].id, STORE_TEXT, observation="network_payload", needed_fault="process_kill"
                )
            ]
        }
    )
    r = requirements_draft.draft("synthetic-main", snap, model, max_calls=5).data.requirements[0]
    assert (r.observation, r.needed_fault) == ("network_payload", "process_kill")


def test_long_documents_are_split_and_the_call_limit_is_checked_before_calling():
    record = IngestRecord("doc-x", "src", "listed", "a" * 64, 1, "2026-12-21", 3, 3, "")
    chunks = tuple(Chunk(f"doc-x:p{n}:0", "src", "doc-x", str(n), "あ" * 7000) for n in range(1, 4))
    assert len(requirements_draft.batches(chunks)) == 3
    model = FakeModel()
    with pytest.raises(requirements_draft.DraftError, match="上限 2 回"):
        requirements_draft.draft("doc-x", Snapshot(record, chunks), model, max_calls=2)
    assert model.calls == []


def test_write_does_not_overwrite_an_existing_list(corpus):
    snap = snapshot_of(corpus)
    model = FakeModel({"requirements": [item(snap.chunks[0].id, SEND_TEXT, confirm_by="interview")]})
    data = requirements_draft.draft("synthetic-main", snap, model, max_calls=5).data
    path = requirements_draft.write(data, corpus)
    assert requirements.load(corpus, "synthetic-main") == data
    with pytest.raises(requirements_draft.DraftError, match="上書きしない"):
        requirements_draft.write(data, corpus)
    assert json.loads(path.read_text(encoding="utf-8"))["requirements"][0]["reviewed"] is False


def test_cli_dry_run_reports_the_number_of_calls_without_a_model(corpus, monkeypatch, capsys):
    monkeypatch.setenv("DOMAID_AI_CORPUS", str(corpus))
    monkeypatch.delenv("DOMAID_AI_DATABASE_URL", raising=False)
    assert cli.main(["requirements", "draft", "synthetic-main", "--dry-run"]) == 0
    assert "1 回呼びます" in capsys.readouterr().out
    assert cli.main(["requirements", "draft", "unknown-doc", "--dry-run"]) == 2


def test_cli_draft_uses_the_metered_model_and_writes_the_file(corpus, monkeypatch, capsys):
    monkeypatch.setenv("DOMAID_AI_CORPUS", str(corpus))
    monkeypatch.delenv("DOMAID_AI_DATABASE_URL", raising=False)
    cid = snapshot_of(corpus).chunks[0].id
    model = FakeModel({"requirements": [item(cid, SEND_TEXT, confirm_by="interview")]})
    monkeypatch.setattr(cli, "_metered_model", lambda store: model)
    assert cli.main(["requirements", "draft", "synthetic-main"]) == 0
    assert "要求 1 件（すべて未確認）" in capsys.readouterr().out
    assert (corpus / "requirements" / "synthetic-main.json").is_file()
    # 2回目は上書きせずに止まる。
    model2 = FakeModel({"requirements": []})
    monkeypatch.setattr(cli, "_metered_model", lambda store: model2)
    assert cli.main(["requirements", "draft", "synthetic-main"]) == 1


def test_draft_keeps_axes_and_drops_items_with_unknown_axis_values(corpus):
    snap = snapshot_of(corpus)
    cid = snap.chunks[0].id
    model = FakeModel(
        {
            "requirements": [
                item(
                    cid,
                    STORE_TEXT,
                    observation="database_rows",
                    rasis=["integrity"],
                    processes=["development"],
                    test_levels=["system"],
                ),
                item(cid, SEND_TEXT, confirm_by="interview", rasis=["performance"]),
            ]
        }
    )
    result = requirements_draft.draft("synthetic-main", snap, model, max_calls=5)
    [r] = result.data.requirements
    assert (r.rasis, r.processes, r.test_levels) == (["integrity"], ["development"], ["system"])
    assert result.dropped[0]["reason"] == "rasis の値が不正"
    schema_item = model.calls[0]["schema"]["properties"]["requirements"]["items"]["properties"]
    assert set(schema_item["processes"]["items"]["enum"]) == set(requirements.PROCESSES)
