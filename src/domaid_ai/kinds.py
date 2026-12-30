"""domaidの観測の種類（domaid の src/coverage.rs の ObservationKind と support）。

AIの試験範囲の案は、この一覧の種類だけを使う。domaid側でも登録時に検査する。
写した元: Suisan-dev/domaid の src/coverage.rs。domaidの側が一覧を tests/contract/agent/observation-kinds.json に
書き出し、同じファイルをこのリポジトリの tests/contract/domaid/ に置く。名前と扱いがそのファイルと
一致することを tests/test_contract.py で確かめる。
"""

from __future__ import annotations

JUDGED = "judged"
RECORDED_ONLY = "recorded_only"
INFERENCE = "inference"
UNSUPPORTED = "unsupported"

OBSERVATION_KINDS: dict[str, str] = {
    "exit_code": JUDGED,
    "stdout": JUDGED,
    "stderr": JUDGED,
    "stored_file": JUDGED,
    "readback_output": JUDGED,
    "server_output": JUDGED,
    "container_log": JUDGED,
    "database_query": JUDGED,
    "browser_text": JUDGED,
    "browser_response": JUDGED,
    "browser_canvas": JUDGED,
    "server_http": JUDGED,
    "database_rows": JUDGED,
    "database_relation": JUDGED,
    "browser_attribute": JUDGED,
    "browser_header": JUDGED,
    "browser_cookie": JUDGED,
    "sent_mail": JUDGED,
    "session_id_randomness": JUDGED,
    "screen_structure": JUDGED,
    "http_exchanges": JUDGED,
    "program_observation": JUDGED,
    "reported_observation": JUDGED,
    "traffic_summary": RECORDED_ONLY,
    "code_inspection": INFERENCE,
    "network_payload": UNSUPPORTED,
    "distributed_trace": UNSUPPORTED,
    "external_destination": UNSUPPORTED,
    "production_environment": UNSUPPORTED,
}

HUMAN = "human"

# domaid が試験で起こせる故障（domaid の `src/trial.rs` の `TrialFault`）。要求の一覧の下書きで、観測に必要な故障の候補に使う。
# `normal`（故障なし）と、基盤の側の観測を止める `skip_state_read`（対象に起こす故障ではない）は入れない。
TRIAL_FAULTS: dict[str, str] = {
    "storage_read_only": "保存先を書き込み不可にする",
    "storage_is_directory": "保存先に同名のディレクトリを置く",
    "network_unavailable": "外部への通信を遮断する",
    "storage_directory_read_only": "保存先のディレクトリを書き込み不可にする",
    "server_not_started": "待つプロセス（受信側など）を起動しない",
    "database_stopped": "データベースのコンテナを止める",
    "database_unreachable": "対象とデータベースの間の通信を切る",
    "volume_read_only": "保存先のボリュームを読み取り専用にする",
    "http_rejected": "宣言したHTTP要求を試験用サーバーで拒否する",
    "relay_cut": "対象とDBの間の接続を、指定した文の途中で切る",
    "process_terminated": "操作の途中で、対象のプロセスに終了の合図（SIGTERM）を送る",
    "process_killed": "操作の途中で、対象のプロセスを強制終了する（SIGKILL）",
}

# domaidがその方法でどこまで扱えるか。executable は、domaidの試験で観測して判定できる場合だけ真。
SUPPORT_LABELS = {
    JUDGED: "domaidの試験で観測し、判定できる",
    RECORDED_ONLY: "domaidの記録に残るが、判定には使えない",
    INFERENCE: "推定（実行の観測ではない）",
    UNSUPPORTED: "domaidでは観測できない",
    HUMAN: "人による確認（domaidの判定ではない）",
}


def support_of(method: str) -> str:
    """確認の方法が、domaidでどこまで扱えるか。人による方法は human。"""
    return OBSERVATION_KINDS.get(method, HUMAN)


# 照合（scan）で、domaidの観測では確かめられない確認の方法。
HUMAN_METHODS = {
    "document_review": "文書・手順書の確認（人）",
    "interview": "担当者への確認（人）",
    "code_review": "コードの確認（人・AIの推定。実行の観測ではない）",
}
