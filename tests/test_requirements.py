"""文書の要求の一覧（corpus/requirements/）。架空の文書と架空の要求だけを使う。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from domaid_ai import corpus as corpus_module
from domaid_ai import requirements
from domaid_ai.server import create_app

TOKEN = "t" * 32
HEADERS = {"X-Domaid-AI-Token": TOKEN}
REPO_CORPUS = Path(__file__).resolve().parents[1] / "corpus"


def sha_of(corpus: Path) -> str:
    return corpus_module.records(corpus)["synthetic-main"].sha256


def write(corpus: Path, data: dict, name: str = "synthetic-main") -> None:
    folder = corpus / "requirements"
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def valid(sha: str) -> dict:
    return {
        "schema_version": 1,
        "document_id": "synthetic-main",
        "sha256": sha,
        "requirements": [
            {
                "id": "r1",
                "text": "保存した記録を利用者ごとに区別する",
                "page": "synthetic.md",
                "observation": "database_rows",
                "reviewed": True,
            },
            {
                "id": "r2",
                "text": "通信が切れても保存した記録が欠けない",
                "page": "synthetic.md",
                "observation": "database_rows",
                "needed_fault": "relay_cut",
            },
            {
                "id": "r3",
                "text": "外部への送信先と送信する項目を文書で定める",
                "page": "synthetic.md",
                "confirm_by": "interview",
            },
        ],
    }


def get(corpus: Path, document_id: str = "synthetic-main"):
    app = create_app(token=TOKEN, corpus=corpus, model=None)
    return TestClient(app).get(f"/v1/requirements/{document_id}", headers=HEADERS)


def test_returns_the_list_with_citations_tied_to_the_ingested_version(corpus):
    sha = sha_of(corpus)
    write(corpus, valid(sha))
    r = get(corpus)
    assert r.status_code == 200
    body = r.json()
    assert body["document_id"] == "synthetic-main" and body["source_id"] == "synthetic"
    assert body["stale"] is False and body["current_sha256"] == sha
    assert body["counts"] == {"total": 3, "reviewed": 1}
    first = body["requirements"][0]
    assert first["citation"] == {
        "document": "合成の安全管理ガイド（試験用）",
        "page": "synthetic.md",
        "sha256": sha,
    }
    assert body["requirements"][1]["needed_fault"] == "relay_cut"
    assert (
        body["requirements"][2]["observation"] is None
        and body["requirements"][2]["confirm_by"] == "interview"
    )
    # 区分は domaid が決める。このサービスは返さない。
    assert all("category" not in item for item in body["requirements"])


def test_a_list_written_for_another_version_is_marked_stale(corpus):
    write(corpus, valid("0" * 64))
    body = get(corpus).json()
    assert body["stale"] is True and body["sha256"] == "0" * 64


def test_token_is_required(corpus):
    write(corpus, valid(sha_of(corpus)))
    app = create_app(token=TOKEN, corpus=corpus, model=None)
    assert TestClient(app).get("/v1/requirements/synthetic-main").status_code == 403


@pytest.mark.parametrize("document_id", ["unknown-doc", "..%2Fcatalog", "SYNTHETIC-MAIN"])
def test_documents_outside_the_catalog_are_not_found(corpus, document_id):
    assert get(corpus, document_id).status_code == 404


def test_a_listed_document_without_a_list_is_not_found(corpus):
    r = get(corpus)
    assert r.status_code == 404 and "まだありません" in r.json()["detail"]


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda d: d["requirements"][0].update(confirm_by="code"), "同時に書けません"),
        (lambda d: d["requirements"][2].pop("confirm_by"), "どちらか"),
        (lambda d: d["requirements"][2].update(needed_fault="relay_cut"), "observation があるとき"),
        (lambda d: d["requirements"][1].update(id="r1"), "重なって"),
        (lambda d: d["requirements"][0].update(observation="Database Rows"), "pattern"),
        (lambda d: d["requirements"][0].update(extra=1), "Extra"),
        (lambda d: d.update(document_id="other"), "document_id"),
    ],
)
def test_malformed_lists_are_rejected_instead_of_returned(corpus, change, message):
    data = valid(sha_of(corpus))
    change(data)
    write(corpus, data)
    r = get(corpus)
    assert r.status_code == 500 and message in r.json()["detail"]


def test_path_of_refuses_ids_that_could_leave_the_folder(tmp_path):
    for bad in ["../x", "a/b", "", "A"]:
        with pytest.raises(requirements.RequirementsError):
            requirements.path_of(tmp_path, bad)


def test_committed_lists_are_well_formed():
    # リポジトリにコミットした一覧は、すべて形が正しく、一覧にある文書のものである。
    catalog = corpus_module.load_catalog(REPO_CORPUS)
    folder = REPO_CORPUS / "requirements"
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        catalog.find(path.stem)
        assert requirements.load(REPO_CORPUS, path.stem) is not None


def test_axes_are_returned_and_default_to_empty(corpus):
    data = valid(sha_of(corpus))
    data["requirements"][0].update(
        rasis=["integrity", "security"], processes=["development"], test_levels=["system"]
    )
    write(corpus, data)
    body = get(corpus).json()
    first, second = body["requirements"][0], body["requirements"][1]
    assert (first["rasis"], first["processes"], first["test_levels"]) == (
        ["integrity", "security"],
        ["development"],
        ["system"],
    )
    assert (second["rasis"], second["processes"], second["test_levels"]) == ([], [], [])


def test_owners_are_returned_and_default_to_unassigned(corpus):
    data = valid(sha_of(corpus))
    data["requirements"][0]["owners"] = ["developer", "operator"]
    write(corpus, data)
    body = get(corpus).json()
    assert body["requirements"][0]["owners"] == ["developer", "operator"]
    # 人が決めていない要求は空（未分類）のまま返す。
    assert body["requirements"][1]["owners"] == []


def test_lists_in_the_repository_leave_owners_unassigned():
    # 負う側は人が決める。コミット済みの一覧に、AI の下書きのまま値が入っていないことを確かめる。
    folder = REPO_CORPUS / "requirements"
    for path in sorted(folder.glob("*.json")):
        loaded = requirements.load(REPO_CORPUS, path.stem)
        assert loaded is not None
        assert all(r.owners == [] or r.reviewed for r in loaded.requirements), path.name


@pytest.mark.parametrize(
    "field, value",
    [
        ("rasis", ["performance"]),
        ("processes", ["coding"]),
        ("test_levels", ["acceptance"]),
        ("rasis", ["security", "security"]),
        ("owners", ["vendor"]),
        ("owners", ["developer", "developer"]),
    ],
)
def test_unknown_or_repeated_axis_values_are_rejected(corpus, field, value):
    data = valid(sha_of(corpus))
    data["requirements"][0][field] = value
    write(corpus, data)
    assert get(corpus).status_code == 500


def test_committed_lists_have_a_valid_shape() -> None:
    """リポジトリに置いた実在の文書の一覧が、形の検査を通ること（文書の本文との突き合わせは、取り込んだ環境でだけできる）。"""
    corpus = Path(__file__).resolve().parents[1] / "corpus"
    files = sorted((corpus / "requirements").glob("*.json"))
    assert files
    for file in files:
        data = requirements.load(corpus, file.stem)
        assert data is not None and data.requirements
