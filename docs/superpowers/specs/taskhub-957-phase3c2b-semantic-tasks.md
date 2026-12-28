# TaskHub #957 Phase 3-C2-B: 意味分類タスクと結果

状態: CORE限定のC2-B実装契約。変更不能なC2-A分類runとC1解析観測を読み、
外部Agent向けtaskを作成して検証済み意味分類結果を保存する。

## 対象範囲

- 1つのproject・classification runから、`subject_key`を明示選択する。
- C2-A actor/listingの基準値、held理由、全subject観測、関連listing発生、候補、
  matching根拠をtask入力に保持する。
- 前後context参照とメタデータは専用のversioned SQLite storeに保存する。
  本文はC1からbounded pagingで読み、C2-B DBには複製しない。
- project、classification run、subject、context window、agent profile、rubric・
  task contract version、C2-A入力、C1参照・本文digest・context metadataをSHA-256
  fingerprintへ含める。同一入力は再利用し、設定や入力が変われば別taskを作る。
- 構造化result batchを全件検証する。I4-B enum、必須理由、profile・task
  fingerprint、evidence参照の型・範囲・task context内所属、optional confidence・
  hold・provenance項目と文字数を検証する。
- 同一resultは既存revisionを返す。内容が変わったresultは新しい変更不能revision
  として保存し、旧revisionを保持する。
- `work_belonging`と`post_kind`を独立分類軸として扱い、C2-A actor/listingや
  acceptanceを変更しない。

## AAArchive I4-B対応表

| AAArchive I4-B | C2-B | 差異・制限 |
| --- | --- | --- |
| 1つのclassification runと選択postからtaskを作成 | `create_tasks(project_uuid, classification_run_id, subject_keys, ...)` | AAArchiveのinteger post IDではなくC2-A `subject_key`を選択。batch上限20件。 |
| profile・context設定を含むfingerprint | project/run/subject、C2-A input、context参照とdigest、window、profile、rubric・contract versionをSHA-256化 | upstreamの正本参照はC2-A run IDとsubject key。 |
| 同一parseの近傍contextとtask get/page | `get_task(..., body_offset, body_chars)`でC1のordinal順に読む | 参照は`(parse_run_id, post_ordinal)`。このC1 schemaにAAArchiveのpost observation IDはない。本文はUnicode文字で最大1000文字ずつ返す。 |
| task inputのC2-A基準値とlisting evidence | actor/listing/reason、held、重複観測、関連listing occurrence、候補、matching evidenceを保持 | C2-Aには意味上のwork/kind値がなく、初期値`unknown`を維持する。 |
| work belonging enum | `target`, `other_work`, `unrelated`, `unknown` | 同じenum。 |
| post kind enum | `main`, `title`, `bonus`, `correction`, `setting`, `notice`, `chat`, `reader`, `unknown` | 同じenum。 |
| result理由、evidence、confidence、hold、actor label、profile、provider、model | 同じ必須・任意項目とI4-B範囲。evidenceは`parse_run_id`と`post_ordinal` | evidenceはtask context内に限る。C1 run IDは小文字SHA-256。 |
| taskあたり1つの変更不能result。同じ再送は冪等 | 同じfingerprintのresultを再利用 | #957仕様に従い、異なる内容は上書きでなく次の変更不能revisionとして追加。 |
| task/resultを既存archive DBへ追加 | 別ファイル`post-semantic-tasks.sqlite3`、schema v1 | B1/C1/C2-AはSQLite `mode=ro`で開き、C2-Bだけ明示初期化する。 |
| MCP task create/get/list/result submit | COREのservice methodのみ | API、MCP、UI、LLM呼び出し、curation、episode復元、production data migrationは対象外。 |

## Storeと境界

`InternalArchiveSemanticTaskService.initialize`は`post-semantic-tasks.sqlite3`だけを
作成する。`open`は未初期化DBを作らない。全SQLite connectionは明示closeする。
B1、C1、C2-A、C2-Bのworkspace identityを照合する。C2-A run/project所有権と、
B1にあるcapture provenance経由のC1 parse run projectを検証する。C1/C2-Aは読み取り
専用である。

contextは選択subjectのC1 thread parse runから取り、前後0〜5件に制限する。
ordinal欠損は欠損contextとして表し、missing/deleted/empty本文状態とC2-Aの重複・
held観測をtask inputに残す。本文page取得時は保存したdigestとmetadataをC1に照合する。

result batchは全件検証してから1つのSQLite transactionで保存する。resultは1つの
project、classification run、task、task fingerprintに所属する。evidence参照は重複
不可で、`parse_run_id`と`post_ordinal`だけを持ち、実在するtask contextに一致する。
result revisionはtask内で一意な連番とfingerprintを持ち、update/deleteを禁止する。

## 検証範囲

CORE testsでtask冪等・設定変更、context順序・境界・欠損、C2-A heldと重複根拠、
本文paging、work/kind enum値、無効evidenceと型・範囲、project/run拒否、同一result
再送とrevision保持、transaction rollback、B1/C1/C2-A DB byte不変を確認する。既存
C2-A suiteを回帰確認する。実Archive workspaceを初期化・移行しない。
