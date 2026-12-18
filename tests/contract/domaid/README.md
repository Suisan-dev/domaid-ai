# domaidとの受け渡しを固定したファイル

このディレクトリのJSONは、domaid（Suisan-dev/domaid）の `tests/contract/agent/` にあるファイルの写しである。
domaidの試験（`tests/coverage.rs`）が、domaidの実際の型と処理で作った送信内容がこのファイルと一致することを確かめる。
このリポジトリの試験（`tests/test_contract.py`）は、同じファイルをHTTPの入力として使う。

| ファイル | 内容 |
| --- | --- |
| `scan-with-screens.json` | 画面の記録を添えた照合（`POST /v1/scan`）の本文 |
| `scan-without-screens.json` | 画面の記録を添えない照合の本文 |
| `plan-with-screens.json` | 画面の記録を添えた試験の案（`POST /v1/plan`）の本文 |
| `observation-kinds.json` | domaidの観測の種類の名前と扱い |
| `investigate-first-round.json` | コードをたどる往復（`POST /v1/investigate`）の1回目の本文（資料は空） |
| `investigate-second-round.json` | 同じ往復の2回目の本文（検索の結果、読み取った範囲、送らないファイルへの理由、一覧） |

- 写した元：Suisan-dev/domaid のブランチ `claude/screen-header-truncation`（切り捨てたヘッダーの名前 `headers_truncated` を含む）。それより前は PR 224。
- 手で書き換えない。domaidの側の内容が変わったら、domaidで `DOMAID_UPDATE_CONTRACT=1 cargo test --locked --test coverage` を実行して書き直し、ここへ写す。
- 内容は架空のデータだけである。
