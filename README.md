# domaid-ai

## English summary

domaid-ai is the Python companion to domaid, an open verification framework where the AI proposes tests but only observed execution records decide pass/fail, with results separated into observed fact, AI estimate, human claim, and unconfirmed. It serves the direction set for domaid on 2026-12-30: quality assurance for software built with AI, a clearer boundary of developer responsibility, and — as the destination — a check an individual can run before publishing. What is not built yet: retrieval here is lexical (character 2-grams and word overlap), not learned; the ingested documents are mostly Japanese; and nothing here identifies dangerous initial states. See the gap list in [domaid docs/requirements.md](https://github.com/Suisan-dev/domaid/blob/main/docs/requirements.md) (Japanese). Licensed under MIT. Documentation is currently in Japanese; an English getting-started guide is planned.

[domaid](https://github.com/Suisan-dev/domaid)に組み込むAIエージェント。モデルは Claude（Anthropic API）か OpenAI API を、運営者が環境変数で選ぶ。

1. **ガイドラインとの照合**：システムの説明（構成・コードの抜粋）を、取り込んだガイドライン・規制・セキュリティの公開基準と照らし、該当しうる要求・確かめ方・未確認の点を、出典（文書・ページ・取得した文書のSHA-256）つきで返す。
2. **対話による試験範囲の決定と結果の説明**：開発者の不安から、domaidの「確かめる部分」の下書きを作る。domaidの試験結果を受け取り、domaidが観測したこと・未確認のことを分けて説明する。
3. **コードをたどった懸念**：対象の操作（例：会員の新規登録）を出発点に、domaidが固定したコミットから返す検索の結果と読み取った範囲を使って、処理の推定と懸念を、根拠の行と確かめ方つきで返す。検索と読み取りの往復はdomaidが回す（`POST /v1/investigate`）。

4. **分野の推定と文書の収集**：リポジトリの説明・パス・依存関係の定義から特徴（扱うデータなど）を推定し（`POST /v1/profile`。`use_model` でモデルにも推定させ、根拠の行をサーバーが確かめる）、一覧に文書がない特徴と、取り込んだ文書が参照している文書の名前（`references`）について、モデルにWeb検索で公開ガイドラインの候補を挙げさせる（`POST /v1/sources/propose`。Claude のときだけ）。了承済みの発行元の一覧ページにリンクされた文書も候補に出せる（`POST /v1/sources/list`。モデルは呼ばない）。サーバーが候補を取得して確かめ、人が了承したものだけを一覧に足して取り込む（`POST /v1/sources/collected`）。

5. **文書の要求の一覧**：文書ごとの要求の一覧（`corpus/requirements/<文書ID>.json`。要求の文・ページ・観測の種類・観測に必要な故障）を、人がレビューしたデータとして返す（`GET /v1/requirements/{document_id}`）。domaid がこれを読み、要求ごとの確かめ方の区分と文書の地図を作る。返すときはモデルを呼ばない。下書きは `domaid-ai requirements draft <文書ID>` で、取り込んだ断片から AI に作らせる（すべて未確認として書く）。

試験の実行と判定はdomaidが行う。このリポジトリのAIは、候補・下書き・説明を作るだけで、合否や観測の状態を決めない。照合の結果は適合・準拠・安全性の判断ではない。設計とdomaidとの接続は [docs/design.md](docs/design.md)、開発の決まりは [AGENTS.md](AGENTS.md)。

## 照合に使う文書

一覧は [corpus/catalog.json](corpus/catalog.json)。各文書には分野（分野を問わない `common`、医療向けの `medical`）と、画面で並べる分類を付けている。今の一覧で分野を問わない文書は、OWASP・NIST・IPA と個人情報保護法の通則編で、そのほかは医療向けである。分野の文書には、照合の候補に入れる条件（`applies_when`。リポジトリの特徴）を付けている。特徴は `POST /v1/profile` で依存の名前・パス・説明から推定し、人が確かめた特徴を照合に渡すと、条件に当てはまる分野の文書と分野を問わない文書だけを使う（[docs/design.md](docs/design.md)）。公開元の掲載ページで題名と取得先を確認した日付を記録し、版の名称は取り込んだ文書を人が確認して記入する。

| 文書 | 公開元 | この開発環境での取り込み（2026-11-05） |
| --- | --- | --- |
| 医療情報システムの安全管理に関するガイドライン（概説編・経営管理編・企画管理編・システム運用編・Q&A） | 厚生労働省 | 取り込めた。表紙は「第 7.0 版」 |
| 医療情報を取り扱う情報システム・サービスの提供事業者における安全管理ガイドライン | 総務省・経済産業省 | 取り込めた（2026-11-06）。取得先（経済産業省）がこの開発環境からHTTP 403のため、運営者が取得したファイルを `--file` で取り込んだ |
| 医療・介護関係事業者における個人情報の適切な取扱いのためのガイダンス | 個人情報保護委員会・厚生労働省 | 取り込めた。表紙は「令和８年４月一部改正」 |
| プログラムの医療機器該当性に関するガイドライン | 厚生労働省 | 取り込めた。冒頭は令和5年3月31日付の通知（題名は人が確認する） |
| OWASP ASVS 5.0 | OWASP Foundation（CC BY-SA 4.0） | 取り込めた |
| NIST SP 800-53 Rev. 5 | NIST | 取り込めた |
| 医療機関・薬局におけるサイバーセキュリティ対策チェックリスト（令和8年6月）とマニュアル | 厚生労働省 | 取り込めた（2026-11-06）。チェックリスト本体は表の形のため文字の抽出が崩れる。照合の根拠にはマニュアルが使える |
| 医療・介護ガイダンスに関するQ&A事例集（令和8年4月改正） | 個人情報保護委員会・厚生労働省 | 取り込めた（2026-11-06） |
| 個人情報の保護に関する法律についてのガイドライン（通則編）（令和8年6月一部改正） | 個人情報保護委員会 | 取り込めた（2026-11-06） |
| 医療機器のサイバーセキュリティ導入に関する手引書（第2版、令和5年3月31日付の改訂の通知と別添） | 厚生労働省 | 取り込めた（2026-11-06） |
| 安全なウェブサイトの作り方 改訂第7版 | IPA | 取り込めた（2026-11-06） |
| NIST Cybersecurity Framework (CSF) 2.0 | NIST | 取り込めた（2026-11-06） |
| OWASP Top 10:2025（日本語訳） | OWASP Foundation（CC BY-SA 4.0） | 取り込めた（2026-11-06）。タグがないためコミットを固定 |

収集で足した文書は、一覧で `origin: "collected"`、分野 `collected`（表示名「収集した文書（人が了承）」）になり、了承した人と日時を `collected` に記録する。収集でモデルに検索させ、サーバーが取得する発行元は、一覧の `publishers` に限る。`applies_to` が空の発行元はどの特徴でも許し、特徴の id を書いた発行元はその特徴だけで許す。最初から置くのは分野を問わない発行元（`go.jp`・`nist.gov`・`europa.eu`・`owasp.org`・`jpcert.or.jp`）だけで、業界団体などの分野の発行元は、洗い出して人が了承したものを足す（洗い出しは未実装）。有償・会員向け・利用規約への同意が要る発行元は `fetch: "manual"` とし、サーバーは取得しない。候補として挙げ、了承すると一覧に足すだけにして、人が入手したファイルを `domaid-ai ingest <文書ID> --file` で取り込む。範囲は人が書き足す。了承したものの置き場所は保存先による（下の「保存先」）。

取り込んだ本文は保存先（PostgreSQL か `corpus/data/`）に置き、リポジトリには入れない。有料の規格（ISO・IEC・JIS。Pマークの JIS Q 15001 を含む）の本文は扱わない。

## 使い方

```sh
uv sync
uv run domaid-ai sources
uv run domaid-ai ingest --all
uv run domaid-ai references                 # 取り込んだ文書が参照している文書の名前と、一覧にあるか
uv run domaid-ai references --resolve-laws  # 一覧に無い法令の候補を e-Gov 法令API で引く（外部へ接続する）
uv run domaid-ai list-page <一覧ページのURL> [--trait <特徴>]  # 了承済みの発行元の一覧ページから文書の候補を拾う（一覧ページだけを取得する）
uv run domaid-ai list-page --all  # corpus/list_pages.json のページをすべて読み、発行元ごとに参照と照らし合わせる
```

### 保存先

一覧はストック（リポジトリの `corpus/catalog.json`。人がレビューしてコミットしたもの）と、その場で集めて人が了承したもの（収集の文書と、そのとき足した特徴）に分け、取り込んだ断片とともに保存先に置く。

| `DOMAID_AI_DATABASE_URL` | 保存先 | 使う場面 |
| --- | --- | --- |
| 設定する（例 `postgresql://user:pass@host:5432/domaid`） | PostgreSQL。ストックの `catalog.json` は読むだけで書き換えない | 複数のサーバー・利用者から同時に書き込む、コンテナのようにディスクが消える環境で動かす |
| 設定しない | `corpus/catalog.json` を書き換え、断片を `corpus/data/` に置く | 手元で1つのプロセスから使う。複数のサーバーから書くと排他が効かない |

PostgreSQL は起動時（`serve`・`sources`・`ingest`）に表を作り、足りない変更を版の順に適用する（複数のサーバーが同時に起動しても一つずつ）。同じURLの収集の文書は、一意の制約と鍵で二重に足さない。取り込みは文書ごとに取得記録と断片を一つのトランザクションで置き換え、照合は同じ時点の取得記録と断片を読む。PostgreSQL に切り替えたら、文書は `domaid-ai ingest --all` で取り込み直す（`corpus/data/` からは移さない）。了承した収集の文書をストックに移す（Git にコミットする）書き出しは、まだない。

ファイルに保存する場合、取り込んだ文書は `corpus/data/<文書ID>/snapshot.json`（取得記録と断片を一つにまとめたもの）に保存する。以前の形式（`record.json`・`chunks.jsonl`）は読まないため、以前に取り込んだ環境では取り込み直す。

```sh
rm -f corpus/data/*/record.json corpus/data/*/chunks.jsonl
uv run domaid-ai ingest --all
uv run domaid-ai sources   # 「未取り込み」の文書が残っていないか確かめる
```

この開発環境から取得できない文書（2026-11-05時点では提供事業者向けガイドラインの経済産業省のPDF）は、運営者が公開元から取得したファイルを指定して取り込む。取り込み時のSHA-256は、指定したファイルの内容から記録する。

```sh
uv run domaid-ai ingest provider-security-main --file ./01gl_20250328.pdf
```

サーバーは運営者が環境変数で設定して起動する。モデルが未設定なら照合・対話は「未設定」と返す。

Claude を使う場合は `DOMAID_AI_PROVIDER=anthropic` を指定する。キーは `ANTHROPIC_API_KEY` から読む（コマンドの引数や設定ファイルには書かない）。

```sh
export ANTHROPIC_API_KEY   # 値はシェルの履歴に残らない方法で設定する（下の「キーの渡し方」）
DOMAID_AI_TOKEN=<16文字以上の共有トークン> \
DOMAID_AI_PROVIDER=anthropic \
uv run domaid-ai serve
```

| 環境変数 | 既定 | 意味 |
| --- | --- | --- |
| `DOMAID_AI_PROVIDER` | なし（OpenAI として扱う） | `anthropic` か `openai` |
| `DOMAID_AI_MODEL` | anthropic では `claude-opus-5-5`。openai では既定なし（未設定） | モデル名。差し替えられる（例：`claude-sonnet-5-5`） |
| `DOMAID_AI_EFFORT` | `high` | anthropic だけ。`low`・`medium`・`high`・`xhigh`・`max` |
| `DOMAID_AI_BASE_URL` | `https://api.anthropic.com` か `https://api.openai.com/v1` | 接続先 |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | なし | 選んだ提供元のキー。ほかの提供元のキーでは代用しない |
| `DOMAID_AI_AUTH=proxy` | なし | プロキシが認証を付ける場合に、キーの代わりに指定する |
| `DOMAID_AI_DATABASE_URL` | なし（ファイルに保存） | 一覧のうち了承したものと、取り込んだ断片を置く PostgreSQL（上の「保存先」） |
| `DOMAID_AI_MONTHLY_BUDGET_USD` | なし（記録だけして止めない） | このサーバーの提供元への月の上限（米ドル、UTC の暦月）。照合・推定・収集を含むすべての呼び出しに掛ける。上限に達すると 429 で止める |
| `DOMAID_AI_COLLECT_STOP_RATIO` | `0.8` | 上限のこの割合に達したら、収集（Web検索）だけ先に止める |
| `DOMAID_AI_DISCOVER_MAX_ROUNDS` | `4` | 発行元の洗い出し（`/v1/publishers/discover`）の周の上限（0周目を含めず数える） |
| `DOMAID_AI_DISCOVER_MAX_TOKENS` | `600000` | 洗い出しの1分野あたりのトークン（入力と出力の合計）の上限 |
| `DOMAID_AI_PRICES` | Claude の主なモデルの定価（2026-12-13 確認） | 単価の追加・上書き（JSON、100万トークンあたりの米ドル、`web_search` は1,000回あたり）。上限を使うときに単価の分からないモデル（OpenAI など）は、これを指定しないと起動しない |

既定のモデルを Claude Opus 5.5 にした理由：照合とコードをたどる往復は、引用や根拠の行をサーバーが検証し、外れた応答は返さないので、モデルの読み違いはそのまま失敗と再実行の費用になる。Opus 5.5 は現行の Opus で、Opus 5 より単価が低い（入力 $4・出力 $20／100万トークン、2026-12 時点）。費用を下げたいときは `DOMAID_AI_MODEL=claude-sonnet-5-5`（入力 $2・出力 $10）や `DOMAID_AI_EFFORT=medium` に変える。Opus 5.5 の effort の既定は medium だが、読み違いの費用が大きいので high を指定している。品質と費用の比較はまだ実際のモデルで測っていない。

Claude では、断り（`stop_reason: "refusal"`）のときに API 側で既定の代わりのモデルへ回す設定（`fallbacks: "default"`）を付けて送る。代わりのモデルが答えたときは、呼び出しの記録の `response_model` がそのモデルの名前になる。断りと出力の上限での打ち切りは、本文を含めずに理由だけを返すエラーにする。

`DOMAID_AI_PROVIDER` を省くと、これまでどおり OpenAI として扱い、`DOMAID_AI_MODEL` が無ければ未設定とする（OpenAI のモデル名は推測で補わない）。`DOMAID_AI_MODEL` が `claude-` で始まるのに提供元を省いたときは、OpenAI へ送らずに起動を止める。

OpenAI を使う場合：

```sh
DOMAID_AI_TOKEN=<16文字以上の共有トークン> \
DOMAID_AI_MODEL=<OpenAIのモデル名> \
OPENAI_API_KEY=<キー> \
uv run domaid-ai serve
```

### キーの渡し方

キーをチャット・Issue・PR・コード・コミットに書かない。

- Claude Code のクラウド環境：環境の設定（Project settings → Cloud environment → 選んだ環境の歯車）の環境変数に `ANTHROPIC_API_KEY=<キー>` を本人が入力する。新しいセッションから読まれる。`api.anthropic.com` には Network secret（プロキシが認証を付ける仕組み）を使えないので、`DOMAID_AI_AUTH=proxy` は使えない。環境変数に置いたキーは、その環境を使う人とセッション内のコマンドから読めるので、使う範囲を絞ったキー（専用のワークスペース、使用量の上限）を作ることを勧める。
- 手元：`read -rs ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY` のように、画面とシェルの履歴に残らない方法で設定する。

2026年12月に mugiurushi-ai から domaid-ai へ改名した。環境変数は `MUGIURUSHI_AI_*` から `DOMAID_AI_*` に、共有トークンのヘッダーは `X-Mugiurushi-AI-Token` から `X-Domaid-AI-Token` に変わった。旧名の環境変数は読み替えず、設定されていればコマンドは新しい名前を示して止まる。

プロキシが `api.openai.com` への認証を付ける環境（Claude Code の Network secret など）では、`OPENAI_API_KEY` の代わりに `DOMAID_AI_AUTH=proxy` を指定する。

送るのは公開文書の断片、開発者が書いた説明、domaidが送るコードの抜粋（非公開のリポジトリは、利用者がdomaidの送る前の確認で選んだ場合だけ）、domaidの結果の文と状態で、実在の人の個人情報・生のログ・認証情報は送らない。OpenAI での `store=False` は Responses の応答を保存させない設定で、不正利用の監視のためのログなどほかの保存は止めない。Anthropic へ送った内容の保存は Anthropic の方針に従う（[docs/design.md](docs/design.md)「送るデータ」）。

## 確認

```sh
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

試験は偽のモデルと架空の文書で行う。実際のモデルのAPIを使う試験（`tests/live`、`DOMAID_AI_PROVIDER` で選んだ提供元）は `DOMAID_AI_LIVE=1` のときだけ実行する。

2026-12-13、発行元の洗い出し（`/v1/publishers/discover`）を実際の Claude（claude-opus-5-5）で「車載ソフトウェア」について0周目と1周目だけ回した（`tests/live` の `test_publisher_discovery_runs_two_rounds_with_web_search_and_server_checks`）。

- 2周で23団体（0周目14、1周目9）。UNECE、自動車技術会（JASO の発行元）、JAMA、JASPAR、J-Auto-ISAC、AUTOSAR、SAE などが出た。1周目の飽和の割合は 0.18 で、2周では飽和しなかった。
- トークンは入力約36万・出力約2.9万、検索30回（定価で約2.3ドル）。0周目の「用語から」の1回だけで入力約13万トークン。
- 確かめは、直したあとの版で保存した地図を確かめ直すと、14団体が verified、9団体が unverified（国土交通省・経済産業省・UNECE・ISO などは、この開発環境から HTTP 403 か 502 で取得できない）、rejected は0。官公庁のページを取得できないため、段階3の団体はなかった。
- 最初の版では、裸のホストが中身のないページを返すサイト（jama.or.jp）と、名前に括弧の付く団体（Eclipse Foundation）を誤って rejected にした。www. の付くホストも見る、括弧の外と中も名前として見る形に直した。
