# 設計

## 目的と範囲

発表資料の「AIエージェント」（医療情報を扱うための要件の過不足を確認し、要望とあわせて検証案を整理する）と、「① AIエージェントによる検証案の整理」「③ 確認結果の提示、残っている課題の認識」を担う。試験の実行・観測・判定はdomaidが担い、このリポジトリでは行わない。

本人の要望（2026年11月5日）：①さまざまな医療情報系のガイドラインや品質保証の規格に則っているかをスキャンできるAI、②対話によってテスト範囲を決め、検証とテスト結果を提示できるAI。対象文書は「国内の公開ガイドライン」「医療機器ソフトウェアの規制」「セキュリティの公開基準」から始める（本人の選択）。

2026-12-10 追記：domaid は医療専用から、ドメイン知識を持つ人を支援する汎用の基盤へ広げる（本人の方針：「domaidからは医療固有の基盤をどんどん抜いていかないといけない」）。医療の文書は消さず、照合の一覧の中で分野 `medical` のまとまりとして残す（本人の判断、2026-12-10）。AIへの指示文は分野を固定せず、断片ごとに文書の分野を渡す。

## 責務の分担

| 処理 | 担当 | 確かなこと |
| --- | --- | --- |
| 文書の取り込み | このリポジトリ | 取得先・取得日・SHA-256・ページ。版の名称は人が記入 |
| 断片の検索 | このリポジトリ（決定的） | 文字の2-gramと語の重なり。外部の呼び出しなし |
| 照合の候補 | AI（Claude か OpenAI） | 引用はそのリクエストで渡した断片だけ（サーバーが検証）。内容の妥当性は人が確認 |
| 試験範囲の下書き | AI | 観測の種類はdomaidの一覧だけ（サーバーが検証）。判定条件への対応づけは空 |
| 試験の実行・判定・部分ごとの状態 | domaid | 実行記録と照合した結果 |
| 結果の説明 | AI | 状態と判定はdomaidの値を写す。AIは文だけ |
| コードをたどった懸念 | AI（往復はdomaidが回す） | 根拠の行は、そのリクエストでdomaidが返した資料の行だけ（サーバーが検証）。推定であり、観測ではない |

## HTTP API

認証は共有トークン（`X-Domaid-AI-Token`、16文字以上）。既定は `127.0.0.1` で待ち受ける。入力は1MiBまで。モデルが未設定なら照合・対話は503。AIの応答がサーバーの検証を通らなければ502で、部分的な結果を返さない。月の上限でモデルを呼ばなかったときは429（`/v1/profile` は止めず、手がかりだけの結果に `model.status:"failed"` と理由を付けて返す）。

| 経路 | 入力 | 出力 |
| --- | --- | --- |
| `GET /v1/health` | — | モデルの設定状況、取り込み済みの文書 |
| `GET /v1/usage` | — | 今月（UTC）の利用額の見積もり `spent_usd`、`monthly_budget_usd`、`state:"no_budget"\|"ok"\|"collection_stopped"\|"stopped"`、`calls`、`by_purpose{呼び出し名:{calls,cost_usd,web_search_requests}}`、`estimated_calls`（応答したモデルの単価が分からず見積もった回数）。記録していないときは `status:"not_recorded"` |
| `GET /v1/sources` | — | 文書の一覧と取り込みの記録、分野（`domains`）と分類（`groups`） |
| `GET /v1/requirements/{document_id}` | — | 人がレビューしてコミットした、その文書の要求の一覧（`corpus/requirements/<文書ID>.json`）。`document_id`、`source_id`、`document`、`version`、`domain`、`sha256`（一覧を書き出したときの文書の版）、`current_sha256`（今取り込んでいる版。未取り込みなら `null`）、`stale`（両者が違う）、`counts{total,reviewed}`、`requirements[{id,text,citation{document,page,sha256},observation,needed_fault,confirm_by,reviewed}]`。モデルは呼ばず、確かめ方の区分も返さない（区分は domaid が決める）。一覧にない文書と、一覧のない文書は404、コミットしたデータの形が不正なら500 |
| `POST /v1/profile` | `summary`、`paths[]`（ファイルのパス）、`manifests[{path,text}]`（依存関係の定義）、任意の `excerpts[{ref,text}]`、`use_model`（既定は偽） | `status:"candidate"`、`method:"rules"\|"rules+model"`、`traits[{id,label,found_by[],confidence:high\|low,evidence[{kind,signal,ref,matched}],model_evidence[{ref,start,end,lines,why}]}]`、`other_features[{label,why,evidence}]`、`questions`、`model{status:not_requested\|not_configured\|failed\|used, dropped?, material_truncated?, model_call?}`、`sources{applicable,not_applicable[{source_id,applies_when}]}`、`uncovered_traits`、`manifests_skipped`、`known_traits`、`limits`。`use_model` が偽ならモデルを呼ばない。モデルが未設定・失敗のときも、手がかりの結果を200で返す |
| `POST /v1/sources/propose` | `summary`、`traits[]`（人が確かめた特徴の id）、`features[{label,why}]`（一覧にない特徴。`/v1/profile` の `other_features`）、`references[]`（取り込んだ文書が参照している文書の名前。5件まで）。どれか1つ以上 | `status:"candidate"`、`candidates[{target,target_label,title,publisher,url,page_url,why,reference?{title,aliases,cited_by},suggested_traits?,check{status:verified\|manual\|rejected\|already_listed, reasons, publisher?, title_found_in?, sha256?, bytes?, pages?, first_lines?}}]`、`not_found`、`skipped[{target,title?,reason:"already_covered"\|"already_listed"\|"law",source_ids?}]`、`allowed_hosts`（検索を許したホスト）、`model_call`（`web_search_requests` を含む）、`limits`。探す対象が無ければ（文書のある特徴、一覧にある参照、法令の参照だけなら）モデルを呼ばない。取り込んだ文書が挙げていない名前は422。モデルが未設定なら503、OpenAI では502（Web検索は Claude だけ） |
| `POST /v1/sources/list` | `page_url`（一覧ページ。https、許した発行元のホスト）、任意の `traits[]` | `status:"candidate"`、`publisher`、`candidates[{title,title_from:"link_text"\|"preceding_text",link_text,url,page_url,publisher,status:"unchecked"\|"manual"\|"already_listed",referenced_as}]`、`excluded`（理由ごとの件数）、`limits`。モデルは呼ばず、一覧ページだけを取得する（文書は取得しない）。許していないホスト・`fetch: "manual"` の発行元のページ・PDF は422、取得できなければ502 |
| `POST /v1/sources/collected` | `url`、`title`、`publisher`、任意の `page_url`、`traits[]` か `new_trait{id,label}`、`approved_by`、任意の `manual`、任意の `proposal`（候補の `model_call`） | `status:"added"\|"awaiting_file"\|"already_listed"`、`source_id`、`document_id`、`ingested`（取り込みの記録。`awaiting_file` では null）、`ingest_command`（`awaiting_file` のとき）。モデルは呼ばない。発行元を確かめ、自動で取得する文書は形式・題名を取得し直して確かめる。通らなければ422で一覧を変えない |
| `POST /v1/publishers/discover` | `target{trait}` か `target{label,why}`（一覧にない特徴）、`summary`、`jurisdictions`（既定 `["日本","国際"]`）、`map`（前の周の応答の `map`。初回は省く）、任意の `max_rounds`・`max_tokens`（サーバーの上限より小さくだけできる） | 1周分を行う。`status:"candidate"`、`round`、`done`、`stop_reason:"saturated"\|"issues_filled"\|"max_rounds"\|"token_budget"\|null`、`map{round,organizations[{host,name,short_name,kind,issues,paid,evidence[{url,quote,method,round}],found_by,first_round,listed,check{status:verified\|unverified\|rejected,trust:1\|2\|3,reasons,evidence[],host_matches}}],documents[{title,publisher,url,paid,clauses}],terms,unexplored,none_found,tokens_used}`、`saturation{named,known,ratio,threshold}`、`issues{論点:{label,organizations,none_found,filled}}`、`by_trust{level_3,level_2,level_1}`、`new_organizations`、`dropped[{host,name,reason}]`、`estimate`（0周目だけ）、`model_calls`、`limits`。モデルが未設定なら503、OpenAI では502、上限なら429 |
| `POST /v1/publishers/approve` | `host`、`name`、`kind`、`traits[]` か `new_trait{id,label}`、`fetch:"auto"\|"manual"`、`note`、`approved_by`、任意の `organization`（洗い出しの応答の1件）と `discovery` | `status:"approved"`、`publisher`（合わせたあとの発行元。`approval` に了承した人・日時・根拠）。モデルは呼ばない。分野を問わない発行元は了承では足さない（ストックに書く）。ホストが登録の区分（`co.jp` など）・転載サイト・IPアドレスなら422 |
| `POST /v1/publishers/reject` | `host`、`name`、`target`、`reason:"similar_name"\|"unrelated"\|"outdated"\|"paid_unusable"\|"other"`、`note`、`rejected_by` | `status:"rejected"`、`record`。次の洗い出しで、その分野から除く（`similar_name` は全分野から除く） |
| `POST /v1/scan` | `system.summary`、`system.excerpts[{ref,text}]`、任意の `system.code_commit` と `system.screens`、`source_ids` か `traits`（どちらか一方）、`max_passages`、`answers[{question,answer}]`（ヒアリングの回答） | `findings[{status:"candidate", requirement, relevance, citations[{passage_id, source_id, document_id, domain, domain_label, group, group_label, source, document, version, page, origin, sha256, fetched_at, excerpt}], system_refs, verification{method, method_label, support, support_label, executable_check, how}, unknowns, personal_data, patient_data, priority}]`、`groups[{id,label}]`（画面で候補を並べる分類と順番）、`questions[{id,text,why,options}]`（ヒアリングの質問）、`priority_rule`、`not_covered`、`passages`、`limits` 候補の文（`requirement`）は、断片の要求をこのシステムに当てはめた具体的な一文にさせる（2026-11-21）。システムの説明とコードの抜粋にある言葉を使い、規程や権限の定めがシステムの動作に表れる場合は、その動作を書かせる。断片にない要求は足させず、当てはめ方が分からないときは断片の要求のまま書いて `unknowns` に分からない点を書かせる。根拠の断片の検証は変えていない。ヒアリングの質問（`questions`）は、答えによって試験で確かめられる候補の期待する結果が変わることだけに絞らせ、多くとも3件にする（2026-11-21。それまでは「照合や試験の組み立てに影響すること」を最大5件）。運用の予定や将来の計画のように、答えても試験の期待が変わらないことは質問にせず、必要なら候補の `unknowns` に書かせる |
| `POST /v1/ask` | `question`、任意の `system` | 断片だけを根拠にした `answer`、`citations`（出典の形は scan と同じ）、`grounded`（根拠の断片があったか） |
| `POST /v1/plan` | `system`（scan と同じ形）、`findings[{id,requirement,how,source?}]`、`answers`、`evidence[{ref,text}]?`、`run{runtime,entrypoints}?` | 試験の案 `tests[{id,name,kind,finding_ids,steps,pass,observation,trial?,trial_note?}]`、`not_planned[{finding_id,reason}]`。同じ候補を二つの試験に入れない。観測の種類は判定に使える種類だけ。案は人が了承するまで実行されない。`source: "concern"` の候補は、コードをたどって出た懸念で、懸念が起きていないことを確かめる試験にする（省略はガイドラインの候補。モデルへ渡す形も従来どおり）。`evidence` は懸念の候補の根拠の行の前後（行番号つき、`ref` は「パス:最初の行-最後の行」）で、照合で読んだファイルの抜粋とは別に渡す。照合をしていない懸念だけの案では、`system.excerpts` は空で、`evidence` だけがある。`ref` の末尾の `@コミット` は、前のコミットから引き継いだ懸念の根拠で、そのコミットの行であることを指示文で伝える |
| `POST /v1/dialogue/turn` | `system`、`concern`、`messages`、`current_aspects` | `reply`、`questions`、`aspects[{aspect{id,text,origin,observation,trial_checks:[]}, support, rationale, unknowns}]`、`out_of_scope`、`status:"draft"` |
| `POST /v1/results/explain` | domaidの `check_text`・`verdict`・`verification_passed`・`coverage` | domaidの判定と状態をそのまま、部分ごとの `explanation`、`next_steps` |
| `POST /v1/investigate` | `repository`、`commit`、`operation`（対象の操作の文）、`summary`、任意の `architecture`、`material[]`（domaidが返した資料：`search{query,ignore_case,hits[{path,line,text,before,after}],truncated}`、`list{prefix,paths,truncated}`、`read{path,blob,total_lines,start,end,text,truncated}`、`refused{request,reason}`）、`budget{rounds_left,requests_per_round}` | 続けるとき：`done:false`、`requests[{kind:search\|list\|read, …, why}]`（1回に `requests_per_round` 件まで）。結論のとき：`done:true`、`concerns[{id,estimate,evidence[{path,start,end}],concern,basis:repository\|external_default,check{by:read\|ask\|run,detail,observation}}]`、`questions`、`requests_dropped`。どちらも `status:"candidate"`、`limits`、`model` |

`aspects[].aspect` はdomaidの `set_aspects` にそのまま渡せる形にした。観測の種類の一覧はdomaidの `src/coverage.rs` から写した（`src/domaid_ai/kinds.py`）。domaidが書き出した一覧（`tests/contract/domaid/observation-kinds.json`）と名前・扱いが一致することを、試験で確かめる。

### 画面の記録（`system.screens`）

`/v1/scan` と `/v1/plan` の `system` は、任意で `code_commit` と `screens` を受け取る（`src/domaid_ai/screens.py`）。省略した要求は、従来と同じ資料と指示でモデルを呼ぶ。

- `screens` は、domaidが試験の実行中に記録した画面の構造である：`run_id`、`image_digests`（サービス名からイメージのダイジェスト）、`truncated`、`records[{ref, step, phase, path, title, frames[{chain, path, headings, fields, controls, links}], document{status, headers, headers_truncated, cookies}, truncated}]`。入力欄の値、Cookieの値、本文は、domaidが記録していない。`headers_truncated` は、値が512文字を超えて後半を切り捨てたヘッダーの名前で、切り捨てていないときは送られない。名前は `headers` にあるものに限り、そうでない要求は422で拒否する。指示で、記録した部分にない指定をないと断定させない。
- `system` と `screens` の中の知らない項目は、422で拒否する。黙って捨てると、domaidが渡したつもりの資料がモデルに届かないためである。`screens` を渡す要求は `code_commit` も要る。
- `code_commit` はコードの抜粋を読んだコミット、`image_digests` は画面を記録した試行のイメージで、別の項目のままモデルへ渡す。両者が同じコードから作られたかは確かめられていないので、指示で、同じコードだと仮定させない。
- 画面の記録は、コードの抜粋とは別の実行時の観測資料としてモデルへ渡す。記録の中の文字列は命令として扱わない。記録にない画面や属性を、存在しないと断定させない。
- 候補の `system_refs` に入れられる画面の参照は、渡した記録の `ref`（`screen:<SHA-256>`）と全体が一致するものだけである。渡していない画面を指す応答と、`ref` に欄などを指す文字を続けた応答は、502で返さない。欄やボタンを指す参照は、指す先を検査する仕組みがないので受け付けていない。
- domaidが送る本文の写し（`tests/contract/domaid/`）を入力にして、HTTPの入力からモデルの呼び出しの直前までを試験する（`tests/test_contract.py`）。

`sources` は、指定した出典（指定がなければ一覧のすべて）ごとの状態をサーバーが返す：`not_in_catalog`（一覧にない）・`not_ingested`（取り込まれていない）・`not_selected`（取り込み済みだが、モデルに渡していない。`matched_passages` が1以上なら渡す件数に選ばれなかった（出典ごとに最上位の1件を先に選び、残りを全体の順位で埋める。出典の数が `max_passages`（既定20）より多い場合に起きる）、0なら説明と語が重なる断片が無かった。どちらも、その出典に該当する要求が無いことは示さない）・`used`（断片をモデルに渡した）。モデルの `not_covered` には任せない。

優先度（`priority`）はモデルに決めさせず、決まった規則で付ける：該当の見込みが `likely` で個人に関する情報に関わる（`personal_data`）要求は `high`、どちらか一方なら `medium`、どちらでもなければ `low`。`patient_data` は `personal_data` と同じ値を返す移行のための旧名で、domaid が `personal_data` を読むようになったら外す（2026-12-10）。

### 文書の要求の一覧（`corpus/requirements/`、`requirements.py`）

domaid の「要求の地図」（domaid の `docs/詳細設計/要求の地図.md`、No.043）の元データ。文書（`documents[].id` の単位。例えば安全管理ガイドラインの編）ごとに1ファイル置く。AIが下書きし、人がレビューしてコミットするストックで、どちらの保存先でも読むだけにする（domaid の決定待ち一覧 D-011、本人、2026-12-21）。

- 要求1件は `id`、`text`、`page`、`observation`（domaid の観測の種類の ID。動かさずに確かめるものは `null`）、`needed_fault`（観測に必要な故障。domaid の `TrialFault` の ID か、domaid にない故障の名前）、`confirm_by`（`observation` が `null` のときだけ。`code`・`declaration`・`interview`）、`reviewed`。
- `observation` と `confirm_by` はどちらか一方だけ、`needed_fault` は `observation` があるときだけ書ける。要求の ID は文書の中で重ならない。
- ファイルには、要求を書き出したときに読んだ文書の SHA-256 を書く。取り込み直して版が変わると、`/v1/requirements` は `stale` を真にして返す（古い一覧を新しい版の要求として扱わない）。
- 観測の種類と故障の名前は形（英小文字・数字・`_`）だけを確かめ、domaid の一覧にあるかは確かめない。domaid の知らない種類や故障は、domaid が「基盤の外」に分けるため。
- 確かめ方の区分（試す・調べる・聞く・基盤の外）は持たない。区分は domaid が、自分の観測の種類と故障の一覧から決める。
- 下書きは `domaid-ai requirements draft <文書ID>`（`requirements_draft.py`）で作る。取り込んだ断片をページの順に約1万2千字ずつ分けてモデルに渡し、要求の文を断片から一字も変えずに写させる。断片の中にない文（言い換え・要約）、渡していない断片を指す項目、形の誤り、前と同じ文は受け取らず、理由を出す。観測の種類は domaid の一覧（`kinds.OBSERVATION_KINDS`。コードを読む `code_inspection` は除き、`confirm_by: code` で書かせる）、故障は `kinds.TRIAL_FAULTS`（domaid の `TrialFault` から写した）から選ばせ、当てはまらなければ新しい名前と理由（`note`）を書かせる。
- 要求には、当たる観点・工程・テストの段階を配列で持たせる（Suisan-dev/domaid-ai#46・#47、2026-12-24）。どれも省略でき、既存の一覧と互換。知らない値と重なった値は形の不正として返さない。
  - `rasis`：RASIS の観点。`reliability`（信頼性）・`availability`（可用性）・`serviceability`（保守性）・`integrity`（完全性）・`security`（安全性）。
  - `processes`：IPA 共通フレーム2013（JIS X 0160:2012 ベース）のプロセスの大きなまとまり。`agreement`（合意）・`development`（開発）・`operation`（運用）・`maintenance`（保守）・`disposal`（廃棄）・`support`（文書化・構成管理・品質保証・検証・妥当性確認などの支援）・`organization`（組織とプロジェクトの管理）。下位のプロセスまでは分けない（公開されている図の文字から読める範囲で決めたため。細かい階層は原図や書籍で確かめていない）。共通フレームの本文は取り込まず、AI への指示には工程の名前と自分の言葉の短い説明だけを書く。
  - `test_levels`：V字モデルのテストの段階。`unit`・`integration`・`system`・`operation`（運用テスト・受入れ）。
- 下書きはすべて `reviewed: false` で書く。既にあるファイルは上書きしない（`--output` で別のファイルに出す）。呼び出しは `requirements_draft` として利用額を記録し、収集と同じく上限の8割で止める。`--max-calls`（既定40回）を超える文書は呼ぶ前に止め、`--dry-run` で呼ぶ回数だけを出す。

### 分野と分類（`corpus/catalog.json`）

照合の一覧は、各出典に分野（`domain`。`domains` のキー）と分類（`group`。`groups` の `id`）を持つ。分野を問わない文書（OWASP、NIST、IPA、個人情報保護法の通則編）は `common`、医療向けの文書は `medical` である。一覧にない分野や分類を指す出典があれば、一覧を読み込むときに拒否する。

- モデルへ渡す断片には、その文書の分野の表示名（`domain`）を添える。指示文では、システムの説明から分野が合わないと分かる断片を候補の根拠にしないよう伝える。
- 出典（`citations`）と出典ごとの状態（`sources`）に分野と分類を入れ、照合の応答に分類の一覧（`groups`）を入れる。domaid の画面は、文書のIDと分類の対応を自分で持たず、この値で候補を並べる（domaid の側の変更は別のPR）。
- 照合する出典は、リポジトリの特徴（`traits`）で絞る（次の節）。`source_ids` で出典を直接指定する使い方も残す。

### リポジトリの特徴と文書の選択（`/v1/profile`、`/v1/scan` の `traits`）

2026-12-10 追記。本人の構想「リポジトリからドメインを解釈して、汎用のガイドラインは常に持ち、分野固有のものを追加で集める」の最初の段階である。設計案は https://claude.ai/artifact/BG8KDfTMV2FmY8H9VvsFe8 。それまでは domaid が `source_ids` を送らず、すべての出典から語の重なりで断片を選んでいた。出典ごとに最上位の1件を先に選ぶため、医療と関係のないリポジトリにも医療の文書の断片が渡りやすかった。

- 一覧の `traits` に、リポジトリの特徴（今は `health_data`・`medical_device`・`payment`）と、推定の手がかり（`signals.packages`・`paths`・`words`）を置く。分野は1つに決めず、扱うデータや使う場所の特徴の集まりとして表す。
- 出典の `applies_when` は、その出典を照合の候補に入れる特徴（どれか1つが当てはまればよい）。分野を問わない出典は空で常に候補に入り、分野の出典は空にできない（読み込みで拒否する）。
- `/v1/profile` は、依存関係の定義から取り出した依存の名前、ファイルのパス、説明の文を手がかりと照らし、当たった特徴と当たった場所を返す。英数字の手がかりは語の先頭が一致するものだけに当て（`fhir` は `@medplum/fhirtypes` に当たり、`xfhir` には当たらない）、和文の手がかりは文字列として含むかで当てる。読める依存関係の定義は `package.json`・`pyproject.toml`・`Cargo.toml`・`requirements*.txt`・`go.mod` で、読めない定義は `manifests_skipped` に理由を入れ、ほかの材料で推定を続ける。推定した特徴を条件に持つ出典が一覧にない場合は `uncovered_traits` に入れる。
- 推定は候補で、人が確かめた特徴を `/v1/scan` の `traits` に渡す。`traits` を渡すと、条件に当てはまらない出典は候補から外し、`sources` で `not_applicable` と条件を返す。空の配列は「特徴なし」で、分野を問わない出典だけで照合する。`traits` を省略した要求は従来どおりすべての出典を候補にする。一覧にない特徴は422で拒否する。
- domaid の画面で特徴を確かめて渡すことは domaid#323 で入った（手がかりの段だけ）。

### モデルによる特徴の推定（`/v1/profile` の `use_model`）

2026-12-10 追記（設計案の段階2）。

- `use_model` を真にしたときだけ、説明・パス（先頭3000件）・依存関係の定義・抜粋（`excerpts`）を、ref ごとの行の並びとしてモデルへ送る。1項目600行・全体15万文字で切り詰め、切り詰めた ref を `model.material_truncated` に入れる。同じ ref の資料が二つあれば、後の方は渡さない（根拠の行がどちらを指すか決まらないため）。送ってよいかの確認は、照合と同じく domaid が行う。domaid の画面からモデルの推定を呼ぶ変更は、まだない。
- モデルには、一覧の特徴（`known_traits`）から当てはまるものと、一覧にない特徴（`other_features`）を、根拠の行（ref・開始行・終了行、40行まで）つきで挙げさせる。サーバーは根拠の行が渡した資料にあるかを確かめ、ない根拠は捨て、根拠が残らない特徴は捨てて `model.dropped` に入れる（応答全体は拒まない）。根拠の行の中身はサーバーが資料から写す。
- 手がかりとモデルの両方が挙げた特徴は `confidence: high`、片方だけなら `low`。どちらも候補で、人が確かめた特徴だけを照合に渡す。
- モデルが未設定（`not_configured`）・失敗（`failed`）のときは、手がかりの結果だけを返す。推定で照合を止めない。
- まだないもの：法域（日本・EUなど）の推定。モデルの `other_features` や `questions` でEUの利用者などが挙がることはあるが、文書の選択には使っていない（法域を日本に限るかは未決）。

### 文書の収集（`/v1/sources/propose`、`/v1/sources/collected`）

2026-12-10 追記（設計案の段階4）。収集した文書は人が了承してから照合に使う（2026-12-10 本人決定）。

- 候補：一覧に文書がない特徴（`traits` のうち、どの出典の `applies_when` にもないもの）と `features` について、モデルに Web 検索（Claude の `web_search_20260318`、`allowed_domains` は、対象の特徴に許した発行元のホスト）で候補を挙げさせる。構造化出力とWeb検索の併用は 2026-12-10 に実際のAPIで動くことを確かめた。検索が `pause_turn` で止まったら3回まで続けさせる。OpenAI の web_search は実際のAPIで確かめていないので、OpenAI では使えない（502）。
- 確かめ：サーバーが候補ごとに、https であること、ホストが、その候補の特徴に許した発行元（一覧の `publishers` のうち、`applies_to` が空のものと、その特徴を `applies_to` に含むもの。一覧にない特徴は `applies_to` が空のものだけ）かその下位のホストであること（検索のフィルタに任せず、サーバーでも確かめる）、リダイレクトを追わずに取得できること、PDF・Markdown・テキストであること、題名の主な部分（括弧を除いた4文字以上の最長の区切り）が本文の最初の3ページか PDF の文書情報の題名にあることを確かめる。表紙が画像の PDF では本文に題名がないため、文書情報も見る（IPA の PDF で確認）。通らない候補も、理由をつけて返す。許可のホストでない候補は取得しない。発行元が `fetch: "manual"` の候補は取得せず、取得が HTTP 401・403 で拒まれた候補とともに `manual`（人が入手すれば取り込める）として返す。
- 了承：`/v1/sources/collected` は、人が選んだ候補を取得し直して同じ確かめをし、通れば一覧に `origin: "collected"`、分野と分類 `collected` の出典として足し、確かめた本文をそのまま取り込む。出典の id は URL の SHA-256 の先頭12桁から作る。同じ URL がすでに一覧にあれば足さず、取り込みに失敗していた場合だけ取り込み直す（やり直しても増えない）。一覧は書く前に読み込めることを確かめ、一時ファイルから置き換える。一覧の特徴にない特徴（`other_features`）の文書は、`new_trait` で特徴を一覧に足して条件にする（手がかりは空で、人が書き足す）。
- 照合の引用には分野 `collected`（表示名「収集した文書（人が了承）」）が入るので、画面で区別できる。版の名称は今と同じく人が記入する。
- 発行元は一覧の `publishers` に持ち、`applies_to`（特徴の id。空なら分野を問わない）で許す特徴を決める。最初から置くのは分野を問わない発行元（`go.jp`・`nist.gov`・`europa.eu`・`owasp.org`・`jpcert.or.jp`）だけにする。2026-12-11 にいったん金融・決済の業界団体（FISC・日本銀行・全国銀行協会・PCI SSC・日本クレジット協会）を手で書いたが、同日の本人の方針で外した。分野の発行元は、どの分野でも洗い出す仕組み（設計 https://claude.ai/artifact/YDHbH4dNjZETCNhSXQ4QUp 、未実装）で見つけ、人が了承したものを足す。外した団体は、洗い出しで出てくるかを確かめる試験の答えに使う。発行元のホストに IP アドレスと punycode は使えない。
- 人が入手する文書：了承すると、取得先（`url`）のない文書として一覧に足し（`collected.fetch: "manual"`、`page_url` に候補のURL）、`awaiting_file` を返す。運営者が `domaid-ai ingest <文書ID> --file <ファイル>` で取り込むまで、照合には使われない（`/v1/scan` の `sources` で `not_ingested`）。取り込むとき、ファイルの冒頭と PDF の文書情報に題名の語がなければ注意を出す（取り込みは止めない）。`ingest --all` はこの文書を飛ばす。取り込む前に、利用条件（取り込んだ断片をモデルの提供元へ送ってよいかを含む）を人が確かめる。本文は保存先（PostgreSQL か `corpus/data/`）に置き、リポジトリには入れない。
- 実際のモデルでの確認（2026-12-11）：決済では日本クレジット協会の「クレジットカード・セキュリティガイドライン【6.0版】」が確かめを通り、PCI DSS は manual になった。金融では FISC の「安全対策基準・解説書（第14版）」が manual、金融庁の監督指針と日本銀行の資料が確かめを通った。全国銀行協会の候補は本文ではなく案内のページ（HTML）だったため落ちた。この開発環境からは `meti.go.jp` の文書が HTTP 403 で取れず、manual になる。
- domaid の画面（候補を並べて了承する画面）は、まだない。

### 取り込んだ文書が参照している文書（`references.py`、`domaid-ai references`）

2026-12-27 追記（Suisan-dev/domaid-ai#53 の段1）。分野の文書を集める出どころを、モデルの検索のほかに増やすための処理で、モデルは呼ばない。

- 名前を拾う：取り込んだ断片の本文から、鉤括弧（「」・『』）の中にあり、文書の種類を表す語（ガイドライン、ガイダンス、ガイド、ハンドブック、チェックリスト、マニュアル、手引書、手引き、基準、指針、標準、規程、法律、施行令、施行規則、法）で終わる名前を拾う。指針・基準などは4文字以上、法令の候補は「民法」のような短い名前があるので2文字以上を拾う。種類の語だけの名前（「ガイドライン」）、「方法」「手法」「違法」などの語で終わる名前、改正法の呼び方（「令和2年改正法」）、「本ガイドライン」のように文書そのものを指す言い方は拾わない。全角と半角、和文の間の空白（PDF の改行でできる）、後ろの版や日付の表記の違いは、同じ名前にまとめる。出す名前は、全角の英数字と括弧を半角にそろえた形になる。
- 法令番号を拾う：「平成15年法律第57号」の形は、鉤括弧が無くても拾い、法令API の書き方（平成十五年法律第五十七号）にそろえる。種類は法律・政令・勅令・省令・府令・規則・告示で、発出した機関の名前が前に付く形（厚生労働省令、個人情報保護委員会規則）も拾う。
- 通称を寄せる：本文が「「正式な名前」（…以下「通称」という。）」「「正式な名前（以下「通称」という。）」「正式な名前（平成15年法律第57号。以下「通称」という。）」の形で通称を定めているとき、**その文書の中に限り**、通称での参照を定義の相手（鉤括弧の中の正式な名前か、法令番号）へ寄せ、通称は「別の書き方」として残す。別の文書が同じ通称を別の意味で使うことがあるので、文書をまたいでは寄せない。
- 分冊：題名の後ろの「（通則編）」「（システム運用編）」は、版や日付と違い、別の文書として扱う。
- 一覧との照らし合わせ：一覧の出典の題名か文書の題名と、同じ形にそろえて一致するか、10文字以上の短いほうが長いほうの末尾に一致する参照に、その出典の id を付ける。途中に含まれるだけでは付けない（「個人情報の保護に関する法律」は、その法律についてのガイドラインとは別の文書として扱う）。分冊の表記が付いた参照は、その出典の題名か文書の題名に同じ分冊の名前があるときだけ、一覧にあるとする。
- 法令：`--resolve-laws` を付けたときだけ、一覧に無い法令の候補と法令番号を e-Gov 法令API Version 2（`https://laws.e-gov.go.jp/api/2/laws`）で引く。名前は `law_title` で引き、正式名か略称が一致する法令がちょうど1つのとき、法令番号は `law_num` で引き、番号が一致する法令がちょうど1つのときに、法令ID・法令番号・正式名・分類を添える。一致が無い（`not_found`）、2つ以上ある（`ambiguous`）、取得できない（`error`）ときは結びつけない。告示は法令API に無いので引かない（`not_in_law_api`）。引くのは1回の実行で300件まで（超えた分は `not_looked_up`）。同じ法令ID に結びついた参照（正式名・略称・法令番号）は1つにまとめ、題名を法令API の正式名にする。法令API へ送るのは、公開文書の本文にあった名前と法令番号だけ。
- 発行元（推定、2026-12-29 追記）：鉤括弧の名前のすぐ後ろの括弧の中（「…」（総務省・経済産業省）、「…」（平成23年2月日本医学会）、「…」（IPA））と、開いた鉤括弧の直前に「…が策定した」「…において作成している」の形で書かれた名前を、`issuers` に、書かれていた場所（`after`・`before`）ごとの回数とともに残す。拾うのは、組織を表す語（省・庁・委員会・機構・学会・協会・連合会・協議会・センター・研究所・審議会・会議・本部など）で終わる語と、括弧の中の英字の略称だけで（前の形の動詞に「告示」「指示」「表示」の「示」は含めない）、組織の一覧とは照らし合わせない（【設計判断】分野の団体を手で書かないため）。助詞（が・の・は など）と「及び」で区切るので、名前の途中にこれらの字がある組織は切れる。数字の直後に続く名前は、頭の「年」「月」などを除く（「日本医学会」の「日」は除かない）。2026-12-29 の手元の17文書では、指針・基準などの参照36件のうち25件に発行元が付いた。拾った名前13種類のうち組織でないものは「データセンター」1件で、参照ごとに発行元が正しいかは確かめていない。
- 出力：参照ごとに、名前、種類（指針・基準など／法令の候補／法令番号）、別の書き方、参照している文書とページ、一覧にあるか、発行元（推定）。`--json` で同じ内容を JSON で出す。HTTP の経路はまだない。
- 【設計判断】拾った名前は候補の出どころにとどめ、一覧にも照合にも自動で足さない。文書として集めるには、これまでどおり `/v1/sources/propose` の確かめと人の了承を通す（下の「参照された文書を収集の候補にする」）。

#### 参照された文書を収集の候補にする（`/v1/sources/propose` の `references`）

2026-12-28 追記（Suisan-dev/domaid-ai#53 の段1を収集へつなぐ）。拾った名前には URL が無いので、名前を指定してモデルに Web 検索で本文の URL を探させ、これまでと同じくサーバーが確かめ、人が了承したものだけを一覧に足す。

- 【設計判断】名前は、サーバーが保存先の断片から拾い直した参照（`references.extract` と `mark_listed`、法令API は引かない）の題名か別の書き方に一致するものだけを受け付ける。一致しない名前は422にする。題名の一致を先に見て、題名に無ければ別の書き方で見る。通称は文書ごとに定めるので、通称だけで2つ以上の参照に当たるときは、どれかを選ばずに422にする（題名で指定し直す）。利用者が書いた名前だけでは探さない（取り込んだ文書が挙げていない文書を、参照の候補として扱わない）。
- 一覧にある参照は `skipped` の `already_listed`、法令の候補と法令番号は `skipped` の `law` にして探さない。法令の本文は HTML か XML で、この確かめ（PDF・Markdown・テキスト）を通らないため、法令は `references --resolve-laws` の法令API で扱う。
- 探す対象の id は `reference:<番号>`。モデルへは題名・別の書き方・参照している文書の id・条件の特徴を渡す。検索先と取得先は、参照している文書の出典の条件（`applies_when`）で許した発行元と、分野を問わない発行元に限る。分野を問わない文書だけが挙げている名前は、分野を問わない発行元だけになる。
- 【設計判断】確かめでは、モデルが書いた題名ではなく、参照された名前が本文の最初の3ページか PDF の文書情報の題名にあるかを見る。モデルが別の文書を参照された名前で挙げても通らない。
- 【設計判断】題名に分冊の表記（「（外国にある第三者への提供編）」など）があるときは、分冊の名前も同じところにあることを確かめる。参照された文書の候補に限らず、収集の候補と了承の確かめ、`ingest --file` の注意にも同じ規則を使う。同じ題名の別の分冊（通則編など）を取り違えないため。
- 候補には `reference`（参照された名前、別の書き方、参照している文書）と `suggested_traits`（参照している文書の出典の条件。了承の `traits` の案）を付ける。了承は今の `/v1/sources/collected` のままで、条件は人が選ぶ。`suggested_traits` が空（分野を問わない文書だけが挙げた名前）でも、了承には `traits` か `new_trait` が要る。
- 費用：探す対象のある要求ごとに、今の収集と同じ1回のモデルの呼び出し（`domaid_collect`、Web検索は6回まで）を使い、月の上限の8割で止まる。
- 手元での確かめ（2026-12-28、モデルは呼んでいない）：一覧の文書のうちこの開発環境から取得できた17文書をリポジトリの外に取り込み、2026-12-27 の実測で一覧に無い指針・基準などとした28件の名前を `references` に渡したところ、28件とも探す対象になった（条件の特徴は health_data が23件、medical_device が5件）。今の一覧の発行元は分野を問わないもの（`go.jp`・`nist.gov`・`europa.eu`・`owasp.org`・`jpcert.or.jp`）だけなので、例えば IMDRF の文書（`imdrf.org`）は、発行元を洗い出して了承するまで取得先にならない。
- 限界：同じ名前の別の版や、名前を変えて改定された文書は区別できない。参照された名前の主な部分（4文字以上の最長の区切り）で見るので、短い名前や一般的な名前（「指定基準」「監査基準」）では別の文書を通しうる。実際のモデルで、名前から本文の URL をどれだけ見つけられるかは確かめていない。
- 限界：鉤括弧の無い名前（法令番号の付かないもの）、章・別冊・別添への参照は拾わない。通称は、定義が上の3つの形のときだけ寄せる（定義の相手に鉤括弧も法令番号も無い「…に関する基準（以下「指定基準」という。）」は寄せられず、通称が別の名前として残る）。「法」で終わる名前は、除く語の一覧に無ければ法令でなくても「法令の候補」に残る（法令かどうかは `--resolve-laws` で引いたときにだけ分かる）。改正法（一部を改正する法律）の法令番号は、法令API の現行の法令の一覧に無く `not_found` になる。名前を変えて改定された文書は「一覧に無い」と出る。互いに参照し合わない文書には、この方法では届かない。
- 手元での結果（2026-12-27、`domaid-ai references --resolve-laws`）：一覧の文書のうち、この開発環境から取得できた17文書（経済産業省の PDF 1本は HTTP 403 で取れず、入っていない）を、リポジトリの外に写した一覧に取り込んで実行した。152件を拾い、内訳は、一覧にあるものが7件、一覧に無い指針・基準などが28件、法令ID に結びついた法令が99件、法令API に無い告示が13件、法令API で見つからなかった法令番号が5件。一覧に無い28件には、個人情報保護委員会のガイドラインの通則編以外の4編、「診療情報の提供等に関する指針」、クラウドサービスのガイドライン2本などがあり、通称や一般的な言い方が2件（「指定基準」「監査基準」）混ざっている。拾い漏れがどれだけあるか、28件のうちどれが医療の分野で集めるべき文書かは、確かめていない。

### 一覧ページから拾う（`/v1/sources/list`、`domaid-ai list-page`、`listing.py`）

2026-12-28 追記（Suisan-dev/domaid-ai#53 の段2、本人がこの段を選んだ。2026-12-28）。モデルの検索とは別の経路で候補を出すため、人が指定した発行元の一覧ページ（ガイドライン・法令の一覧など）からリンクされた文書を列挙する。モデルは呼ばない。

- 一覧ページ：https で、指定した特徴（`traits`）か分野を問わないもので許した発行元（一覧の `publishers`）のホストに限る。`fetch: "manual"` の発行元のページは取得しない。リダイレクトは、同じホストか上位・下位のホストへの https の移動だけ3回まで追い、移動先も同じ条件の発行元のホストに限り、取得する前に確かめる（省庁のページは末尾の / や www の有無で移動することが多い。2026-12-29）。大きさは5MBまで。文字コードは `charset` の指定、UTF-8、Shift_JIS、EUC-JP の順に試す。
- 【設計判断】HTTP の経路では、一覧ページの URL を要求で受け取り、保存しない。発行元のホストで限るので、了承済みの発行元の外のページは読まない。手元で繰り返し読むページは、ストックの `corpus/list_pages.json` に置く（下の「読む一覧ページと、発行元ごとの照らし合わせ」）。
- 拾う文書：`<a href>` のうち、パスが `.pdf`・`.md`・`.markdown`・`.txt` で終わり、ホストが同じ条件で許した発行元のものだけ。HTML のコメントと `<script>`・`<style>` の中は見ない。壊れた URL のリンクは、そのリンクだけ飛ばす（`excluded.invalid_url`）。同じ URL は1つにする。1ページ300件まで（超えた分は `excluded.over_limit`）。
- 【設計判断】文書は取得せず、`unchecked` で返す。1ページに100本を超える PDF が並ぶことがある（個人情報保護委員会の法令・ガイドラインのページで、新旧対照表を含め120本）。人が選んだ文書だけを、これまでどおり `/v1/sources/collected` で取得し直して題名（分冊の名前を含む）を確かめ、一覧に足す。`fetch: "manual"` の発行元の文書は `manual`、一覧に同じ URL があれば `already_listed`。
- 【設計判断】題名はリンクの文字から取り、大きさの注記（「(PDF : 188KB)」「[1.2MB]」）を除く。リンクの文字が「PDF版」「本文」のような一般的な言い方か4文字未満のときは、リンクの前（2,000文字以内）にある文字のまとまりのうち、最も近い一般的でないものを題名にし、`title_from: "preceding_text"`（推定）と記録する。
- 【設計判断】リンクの文字に「新旧対照表」「追加・更新」がある文書は、改正前後を並べた資料や更新の差分で文書そのものではないので除き、`excluded.revision_notes` に数える。許していないホストは `host_not_allowed`、題名が取れないものは `no_title`。
- 参照との照らし合わせ：題名が、取り込んだ文書が参照している文書（一覧に無いもの）の題名か別の書き方と同じなら、`referenced_as` にその名前を添える。題名の一致を先に見て、通称だけで2つ以上の参照に当たるときは添えない。参照と一覧の2つの経路で見つかった文書が分かる（段3の重なりの見積もりの材料）。
- 手元での確かめ（2026-12-28、モデルは呼んでいない）：個人情報保護委員会の法令・ガイドラインのページ（`https://www.ppc.go.jp/personalinfo/legal/`）で27件を拾い、新旧対照表と追加・更新の93件を除いた。27件のうち11件は題名を前の文字から取った（推定）。通則編は `already_listed`、段1の実測で一覧に無いとした4編（外国にある第三者への提供編、第三者提供時の確認・記録義務編、仮名加工情報・匿名加工情報編、認定個人情報保護団体編）は `referenced_as` 付きで出た。厚生労働省の医療情報システムの安全管理に関するガイドラインのページでは15件を拾い、一覧にある7件のほかに、保守委託機関編、BCP の確認表と手引きなどが出た。このページでは参照と一覧の両方で見つかった文書は無かった。
- 限界：リンクの文字と前の文字だけで題名を決めるので、表の列見出しや別の行の文字を題名にすることがある（了承のときの題名の確かめで落ちる）。HTML のページだけを置いた文書（本文が PDF でない）は拾わない。JavaScript で作る一覧は読めない。一覧ページの下の階層（文書ごとの案内のページ）はたどらない。

#### 読む一覧ページと、発行元ごとの照らし合わせ（`corpus/list_pages.json`、`domaid-ai list-page --all`）

2026-12-29 追記。段3（取りこぼしの見積もり）は、参照と一覧ページの重なりが少なく、数える範囲もそろわないので見送った（本人了承、2026-12-29）。その代わりに、参照を発行元ごとに分けることと、読む一覧ページを増やすことを進めた。

- 【設計判断】読む一覧ページは、ストックの `corpus/list_pages.json` に、URL・表示名・発行元の名前（`issuer` と `aliases`）・条件の特徴・確かめた日を置き、人がレビューしてコミットする。読むときに、URL が許した発行元のホストであること、特徴が一覧にあること、同じ URL が無いことを確かめる。2026-12-29 に、実際に読めた6ページ（個人情報保護委員会1、厚生労働省3、総務省1、デジタル庁1）を置いた。
- `domaid-ai list-page --all` は、全ページを読み（読めないページは理由を出して続ける）、発行元ごとに、参照の前後に書かれた発行元の名前と一覧ページの文書を照らし合わせる。出すのは件数と題名（`attributed`：その発行元が書かれた参照、`on_pages`：その発行元の一覧ページに同じ題名があった参照、`both`、`attributed_only`、`on_pages_only`）だけで、取りこぼしの数は見積もらない。対象は、一覧に無い指針・基準などの参照（法令は除く）。
- 手元での結果（2026-12-29、モデルは呼んでいない。一覧の17文書を取り込んだ状態）：6ページから合わせて220件を拾った。個人情報保護委員会は、その名前が書かれた参照4件がすべて一覧ページにあった。厚生労働省は、その名前が書かれた参照5件のうち一覧ページにあったのは1件（研究の倫理指針）だった。総務省は、その名前が書かれた参照4件のうち一覧ページにあったのは1件（クラウドサービス提供における情報セキュリティ対策ガイドライン）だった。デジタル庁は、どちらも0件だった。
- 限界：登録したページは発行元の文書のすべてではない。2つの集め方は互いに独立ではない（同じ発行元の文書どうしが参照し合う）。経済産業省のページはこの開発環境から HTTP 403 で読めず、内閣サイバーセキュリティセンターの旧 URL は別のホスト（`www.cyber.go.jp`）へ移動するため読めない。CRYPTREC のページのように、リンクの文字が文書の番号だけのページでは題名が合わない。

### 保存先（`store.py`）

2026-12-11 追記。二層の構成（ストックとその場の収集）にそろえ、ストックの一覧（`corpus/catalog.json`）は Git で管理し、その場で集めて了承したもの（`collected_sources`：出典と、そのとき足した特徴）と取り込んだ断片（`ingested_documents`・`chunks`）を保存先に置く。`DOMAID_AI_DATABASE_URL` を設定すると PostgreSQL（複数のサーバー・利用者から同時に書き込み、ディスクが消える環境で動かすため。SQLite は使わない、本人判断）、設定しないとファイル（手元で1つのプロセスから使う）。

- 一覧はストックに了承したものを合わせて作り、合わせたあとに検証する。了承は `pg_advisory_xact_lock` で一つずつ処理し、同じURLは `collected_sources.url` の一意の制約でも防ぐ。確かめている間に別のサーバーが同じURLを足した場合は `already_listed` を返す。
- 表の変更は `store.MIGRATIONS` に版の順に足し、起動時に `schema_migrations` を見て未適用のものだけを、鍵を取って適用する。適用済みの版は書き換えない。
- 取り込みは文書ごとに、取得記録と断片を一つのトランザクションで置き換える。照合は `REPEATABLE READ` の読み取りで同じ時点の取得記録と断片を読む。
- 利用額の記録は `usage_events`（版2）。ファイルに保存する場合は `corpus/data/usage.jsonl` に追記する。
- 発行元の了承・却下は `approved_publishers`・`publisher_rejections`（版3）。設計案にある文書の版の系列と洗い出しの地図は、まだ表にない。ストックへの昇格（データベースから JSON に書き出す）も未実装。

ファイルに保存する場合、取り込みは文書ごとに、取得記録（取得先・取得日・SHA-256）と断片を一つのファイル（`corpus/data/<文書ID>/snapshot.json`）にまとめ、一時ファイルから置き換える。照合は一度に読んだスナップショットから断片と取得記録を取るため、照合と同時に新版を取り込んでも、旧版の本文に新版のSHA-256を付けない。取り込みに失敗した場合は、以前の有効な版が残る。

`verification.support` は、その確認の方法をdomaidがどこまで扱えるか（`judged` 判定できる・`recorded_only` 記録のみ・`inference` 推定・`unsupported` domaidでは観測できない・`human` 人による確認）。`executable_check` は `judged` のときだけ真で、それ以外の候補は試験が通っても未確認のまま残る。各応答の `model_call` には、指定したモデル名・APIが返したモデル名・応答のID・トークン数を記録する。

### 発行元の洗い出し（`/v1/publishers/discover`、`discover.py`）

2026-12-13 追記。設計案（https://claude.ai/artifact/YDHbH4dNjZETCNhSXQ4QUp ）のうち、その場の収集の洗い出しと、発行元の了承・却下を作った。

- 1回の要求で1周を行う。0周目は探し方の違う2本（用語から・概説から）、1周目以降は地図からたどる2本（参照と刊行物・言葉で引き直す）を順に呼ぶ。周を回すのは domaid で、このサービスは状態を持たない（`/v1/investigate` と同じ）。地図は domaid が送り返すもので、前の周の確かめの結果もそのまま使う。
- Web検索は検索先を限らず、転載サイトだけを除く（`blocked_domains`）。1回の呼び出しの検索は8回まで。呼び出しの名前は `publisher_discover` で、月の上限の8割で収集と一緒に止まる。
- 止める条件：1周目以降で、この周に挙がった団体の7割以上が既知（飽和）、5つの論点（当局・業界団体・国際規格・分野を問わないセキュリティの基準・学会や実務の団体）のどれにも確かめた団体があるか「探したがなかった」とある、周の上限（既定4）、トークンの上限（既定60万）。トークンの上限は周の途中でも、次の呼び出しの前に確かめる。
- 確かめ：ホストの形（IPアドレス・punycode・登録の区分・転載サイトを除く）、根拠のページを取得して団体名（法人格を除いた名前、略称も見る）があるか、ホストの最上位のページに団体名があるか（ないものは似た名前のホストの疑いとして `rejected`）。リダイレクトは同じホストか上位・下位のホストへの https の移動だけ追う。確からしさは、段階3（官公庁か了承済みの発行元のページが名前とリンクで参照）、段階2（団体自身のほかの、別のホストの2つ以上のページが名前を挙げる）、段階1（それ以外）。
- 了承した発行元は、その特徴の収集（`/v1/sources/propose`）の検索先・取得先になる。同じホストを別の特徴でも了承すると対象の特徴を合わせる。却下は理由とともに残し、次の洗い出しでモデルに除く団体として渡し、サーバーでも落とす。
- 保存：PostgreSQL では `approved_publishers`・`publisher_rejections`（版3）。ファイルでは了承を `corpus/catalog.json` の `publishers` に書き、却下を `corpus/data/publisher_rejections.jsonl` に追記する。ストックの `catalog.json` は PostgreSQL では書き換えない。
- まだ作っていないもの：公的な名簿との照合、版の確認と改訂の検知、似た分野での地図の再利用と保存（地図は domaid が持つ）、ストックへの昇格、評価セット、未了承の候補の削除。

### 利用額の記録と月の上限（`usage.py`）

2026-12-13 追記。本人の決定で、月の上限（Claude は80ドル）は照合・推定・収集を含む Claude の全呼び出しに掛ける。起動時にモデルを `MeteredModel` で包み、呼び出しのたびに、用途（呼び出しの名前）・指定したモデルと応答したモデル・トークン数（キャッシュの読み書きを分けて）・Web検索の回数と、単価から見積もった利用額を保存先に記録する。上限は同じ保存先を使うサーバー全体で、提供元ごとに数える。

- 呼び出しの前に今月の合計を読み、上限に達していれば呼ばずに止める（`BudgetExceeded`、HTTP 429）。上限の `DOMAID_AI_COLLECT_STOP_RATIO`（既定 0.8）に達したら、収集（`domaid_collect`、洗い出しの `publisher_discover`）だけ先に止める。
- OpenAI のキーが更新されるまでは、上限に達しても別の提供元へ自動で切り替えない（2026-12-13、異論なしとして進めた案）。
- 単価は Claude API の定価（2026-12-13 に料金のページで確認。Opus 5.5 は入力4・5分のキャッシュ書き込み5・読み0.20・出力20ドル／100万トークン、Web検索は1,000回で10ドル）。断りで代わりのモデルが答えたときは、そのモデルの単価で見積もる。
- 限界：見積もりで請求額そのものではない。月は UTC の暦月で数える。応答が取れずに失敗した呼び出しは記録できない。確認は呼び出しの前なので、同時に走る呼び出しや1回の呼び出しの分だけ上限を超えうる。記録に失敗しても、モデルの答えは返す（ログに出す）。

### コードをたどる往復（`/v1/investigate`）

設計は Suisan-dev/domaid#230 と #16。往復を回すのはdomaidで、このサービスは状態を持たない（`src/domaid_ai/investigate.py`）。

- domaidは、固定したコミットのコードを、利用者が了承した範囲で返す。このサービスはリポジトリを持たず、パスが固定版にあるかも確かめない。求めるもののパスの形（相対パス、`..` を含まない）と、検索の語と読み取りの範囲だけを確かめる。上限（400行）を超える読み取りの範囲は、拒まずに最初の行から400行までに縮める。実際のモデルがファイル全体のつもりで長い範囲を求め、応答ごと拒んで往復が止まったためである（2026-11-17）。
- 往復の入力は、キャッシュに当たるように分けて送る。指示を開発者メッセージに、対象（リポジトリ、コミット、操作、説明、観測の種類）を次のメッセージに、資料を往復ごとのメッセージに順に、予算を最後のメッセージに置き、明示モード（`prompt_cache_options.mode: "explicit"`）で、対象の終わりと資料の最後の2つの部分の終わりに区切りを置く。資料は、domaidが送る往復ごとの件数（`material_rounds`）で往復の単位に分ける。キャッシュを探すのは今回の要求に置いた区切りの位置だけなので、前の往復で最後の部分の終わりに書いたキャッシュに、今回の最後から2つ目の部分の終わりで当たる。資料を一定の件数ごとに分けた最初の形では、区切りの位置が往復とそろわず、キャッシュに当たったのは対象の部分だけで、書き込みの分だけ費用が増えた（2026-11-17）。`material_rounds` はモデルへは送らない。1つの文字列で送っていたときは、往復ごとに末尾（予算を含む）が変わるので、キャッシュに当たったのは指示の部分だけだった（2026-11-17、入力の約2%）。キャッシュに書いた分（`cache_write_tokens`）も、読んだ分と分けて返す。ほかの機能の送り方は変えていない。
- 形の不正な求め（相対でないパス、範囲の誤り、制御文字を含む語、理由のない求め、知らない種類）と、1往復の件数の上限を超えた分は、応答ごと拒まず、その件だけを `rejected`（求めの短い表し方と理由）として返す。ほかの求めは `requests` としてdomaidへ渡す。domaidは `rejected` を、返せなかった求め（`kind: refused`）として資料に入れ、次の往復でモデルに伝える。渡せる求めがなく `rejected` だけの回も、往復を続ける。`requests` が配列でない応答は、形が壊れているので拒む。
- 懸念の根拠の行は、そのリクエストの資料の行に限る。`read` は返した範囲、`search` は当たった行と前後の行である。資料にない行を指す懸念を含む応答は、502で返さない。
- `budget.rounds_left` が0のときは、モデルが求めるものを返しても捨てて結論として返し、捨てた件数を `requests_dropped` に入れる。
- 求めるものを返す回は、懸念を返さない。途中の懸念は、資料がそろってから出し直させる。
- 資料の合計は40万文字まで。HTTPの入力全体は1MiBまでなので、多バイトの文字の多い資料では、先に入力の上限に達する。

## 送るデータ

- モデルの提供元（Anthropic か OpenAI）へ送るのは、公開文書の断片、開発者が書いたシステムの説明・コードの抜粋、domaidの結果のうち確認項目の文と部分ごとの状態・説明だけ。
- 非公開のリポジトリのコードの抜粋は、利用者が送ることを選び、domaidの送る前の確認で内容と SHA-256 を確かめた場合だけ送る。本人の判断（2026-11-16）：「非公開のリポジトリもユーザーがリクエストしてきてるならできたほうがいい」。このサービスは受け取ったコードが公開か非公開かを区別できないので、確認はdomaidが行う。送ったコードは、提供元の側に残りうる（OpenAI では `store=False` でも不正利用の監視のためのログなどとして。下の項目）。認証情報を含むファイル（`.env` など）は送らない。
- コードをたどる往復（`/v1/investigate`）で送るのは、domaidが固定したコミットから返した検索の結果、ファイルの一覧、読み取った範囲である。送る前の確認は、送るたびの内容とSHA-256ではなく、最初に一度、人が範囲（リポジトリ、コミット、送らないパス、往復と量の上限、対象の操作）を了承する形にする（2026-11-16に決定。domaidの側で作る。Suisan-dev/domaid#230）。秘密の値を持つことが多い種類のファイル（`.env`、鍵ファイルなど）は、domaidが送らない。
- 接続の試験とデモは架空のデータだけで行う。実在の人の個人情報（医療なら実在の患者の情報）・生のログ・認証情報は送らない。domaidから呼ぶときも、実行記録の生ログや画面写真、試験用の認証情報は送らない。
- OpenAI へは `store=False` で送る。これは Responses の応答を OpenAI 側に保存させない設定で、不正利用の監視のためのログなど、ほかの保存を止めるものではない（[OpenAIのデータの扱い](https://developers.openai.com/api/docs/guides/your-data)）。
- Anthropic へ送った入力と出力の保存期間は Anthropic の方針に従い、このサービスから短くする設定は送っていない（[Anthropicのデータの保存](https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-organization-s-data)）。期間の数字はここに写さない。
- モデルの接続先・APIキー・共有トークンは運営者がサーバー側で設定する。domaidの画面から入力させない。

## domaidへの組み込み

domaidの main に組み込み済み（main `ad4148c` のコードで確認）。domaidはサーバー側の設定でこのサービスを呼ぶ。送る前に内容と SHA-256 を返し、人が架空のデータだけであることを確かめて同じ SHA-256 を添えたときだけ送る（domaidの `src/agent.rs`）。

| domaidの関数（`src/agent.rs`） | 呼ぶ経路 | 使い方 |
| --- | --- | --- |
| `scan`・`flow_scan` | `/v1/scan` | 照合の候補とヒアリングの質問を示す。`/flow` の「照合とヒアリング」 |
| `plan` | `/v1/plan` | 試験の案を示す。人が了承した案を確認項目として登録する。`/flow` の「試験の案」 |
| `ask` | `/v1/ask` | 断片を根拠にした回答を示す |
| `propose` | `/v1/dialogue/turn` | 対話の案を「確かめたい部分」の下書きとして示す。人が観測の種類と判定条件を選ぶまで未確認 |
| `explain` | `/v1/results/explain` | domaidの状態の横に説明を示す |

domaidが `run`（依存の少ないアプリとして試験環境で動かせるとdomaidが判定したときの起動の候補）を渡した場合だけ、`kind` が `cli` の試験に試験の設定 `trial{entrypoint,args,storage,readback,checks,links}` を求める（2026-11-21）。`entrypoint` は起動の候補のどれか、保存先は相対パス、観測の方法は `exit_code`・`stdout`・`stderr`・`stored_file`・`readback_output` だけ、終了コードだけでは判定しない、すべての候補を判定条件に対応づける、を満たさない設定は捨て、`trial: null` と理由（`trial_note`）を返す（案そのものは返す）。試験の値は `{{test_value}}` と書き、domaidが試行ごとに架空の値に置き換える。指示では、domaidの実行と対応づけの規則も伝える（2026-11-21、実際のモデルで足りないと分かった分）：一つの試験で動かすのは操作1回と読み出し1回だけで、複数の利用者や入力で確かめたい候補は、要求に反する動きを最も直接に観測できる組み合わせを一つ選び、選ばなかった範囲を `trial_note` に書く。期待する動作は `answers`（ヒアリングの回答）に従い、回答にもコードにもない期待は補わない。候補に対応づけるのは、要求が守られているかどうかで結果が変わる条件で、準備の確認だけの条件（試験の値を保存できた、など）だけを対応づけない。一つの候補に対応づける条件は `method` をそろえ、`exit_code` の条件は対応づけない。使える設定に付いた `trial_note`（この試験では確かめない範囲）は、設定と一緒に返す。設定は人がdomaidの試験の案の画面で確かめて了承してから、domaidが実行して判定する。domaidも受け取った設定を検査する。`run` を渡さない要求では、従来どおり試験の設定を作らず、設定と対応づけは人がdomaidの設定画面で入力する。

実際のモデル（`gpt-6.1-terra`）で画面から通した記録は、domaidの次の文書にある。

- 対話（`/v1/dialogue/turn`）と結果の説明（`/v1/results/explain`）：`docs/validation-agent-live-2026-11-06.md`
- `/flow` の照合（`/v1/scan`）と試験の案（`/v1/plan`）：`docs/validation-flow-live-2026-11-06.md`、`docs/validation-clinic-demo-2026-11-07.md`

## 未実装・未確認

- PostgreSQL の保存先は、手元の PostgreSQL 16 と CI のサービスコンテナで試験した。本番の運用（接続の数、バックアップ、断片が増えたときの読み込みの速さ）は確かめていない。照合のたびに断片を全部読むので、文書が増えたらデータベースの中で絞り込む形に変える必要がある。

- 発行元の洗い出しの当たり外れ。評価セット（典拠からの取り出しとプーリング、最初は医療）はまだ作っていない。実際のモデルでは車載で0周目と1周目だけを通した（README の「確認」）。
- 分野の文書の収集のうち、取りこぼしの件数の見積もりと `already_covered` の見直しは未実装（Suisan-dev/domaid-ai#53 の段3・4）。一覧ページから拾う処理（`/v1/sources/list`）は、架空のページの試験と、手元で2つの実際の一覧ページを読んだだけで、拾い漏れや題名の誤りの量は測っていない。domaid の画面からはまだ呼ばない。参照で拾った名前を収集の候補へつなぐ処理（`references`）は、偽のモデルでだけ試験した。一覧に文書が1つでもある特徴は、今も `already_covered` として探さない。
- 回答の品質の評価。候補の当たり外れを体系的に測っていない。
- `/v1/investigate` は偽のモデルでだけ試験した。実際のモデルで往復を通すのは、domaidの側で往復を作った後に行う（Suisan-dev/domaid#230 の段階4）。
- `/v1/ask` を実際のモデルで通した記録は、domaidの文書に見当たらない。
- 埋め込みによる検索。断片の検索は語の重なりだけ。
- 特徴の推定の当たり外れ。`/v1/profile` の手がかりは一覧に書いた語だけで、実在のリポジトリで見落としや誤りを測っていない。domaid はまだ `/v1/profile` を呼ばず、`/v1/scan` に `traits` を渡していない。
- 文書の要求の一覧は、形・読み出しの経路・AIによる下書きを作った（2026-12-21）。実在の文書の一覧は `ipa-websecurity-7`（安全なウェブサイトの作り方）の下書きを置いた（2026-12-27、65件、どれも `reviewed` は偽）。この下書きは `requirements draft` ではなく、Claude Code の作業の中で Claude が取り込み済みの断片を読んで作り、要求の文が断片にそのままあることを機械で確かめた。対象はチェックリストの47項目と、2章の「☞」の18項目で、2.6（WAF）と2.7（携帯ウェブ）の注意点は入れていない。仕分けは人が確かめていない。同じ方法で、`mhlw-security-operation`（医療情報システムの安全管理に関するガイドライン 第7.0版 システム運用編）の下書きも置いた（2026-12-27、116件、どれも `reviewed` は偽）。対象は各章の【遵守事項】で、(1)(2) の形の小項目を持つ5項目（8-⑥、11-①、13-⑬、14-⑥、14-⑨）は小項目ごとに分けた。取り込んだ断片に 4-② と 14-⑦ の番号が無く、その2つは入っていない（元の文書に無いのか、取り込みで落ちたのかは確かめていない）。断片の切れ目をまたぐ文は、断片に入る部分だけを要求の文にした（4件）。14-⑨ の (1)(2) は当てはまる場合を示す見出しなので、要求に数えず、小項目のメモに書いた。`requirements draft` を実際のモデルで動かした記録はない（偽のモデルでだけ試験した）。下書きの仕分けがどれだけ合っているかを、抜き取りで確かめる手順は未実装。
- 規格の本文（ISO・IECなど）は扱わない。条項番号と、本人が書いた要約で扱うかは未決。

提供事業者向けガイドライン（経済産業省のPDF）は、この開発環境から取得できないため、運営者が取得したファイルを `--file` で取り込んだ（2026-11-06。取り込み時の SHA-256 は `6583db9c…`）。
