# TaskHub #980 Phase 6-A 実データ移行インベントリ

更新日: 2026-12-30
親タスク: TaskHub #979
対象: ADR `2026-12-26-novelproduction-aaarchive-integration-architecture-design.md` §7–10
状態: 実データ読み取り専用調査。6-B/6-Cの実装判断材料。

## 1. 扱いと調査境界

本書では、ADRで確定した判断、今回の読み取り観測、未確認事項を分ける。ADR §7–10は承認済み仕様として適用し、再承認待ちにはしない。

- 実DBはSQLite URI `mode=ro` と `PRAGMA query_only=ON` で開いた。通常open、schema初期化、migration、修復はしていない。
- 記事・投稿・原稿本文、URL、UUID、slug、rawファイル名、設定値、credentialは成果物に記録しない。件数と匿名aliasだけを記録する。
- AAArchive workspace aliasは`A01`–`A06`、Novel project/database aliasは`P01`–`P11`。このalias順は調査用で、永続IDではない。
- AAArchiveの全SQLiteファイルを走査した時点、各raw hashを照合した時点、Novelのstory DBを調べた時点は同じ瞬間ではない。今回の結果を整合snapshotやbackup受入結果とは呼ばない。
- 今回はDB/raw/設定/serviceを変更せず、serviceのstop/restartもしていない。

## 2. ADRで確定済みの契約

| ADR | 確定事項 | Phase 6-Aへの適用 |
| --- | --- | --- |
| §7 DB ownership | Archive、Novel、Registryそれぞれのowner serviceがDBを操作する。通常runtimeで他service DBをJOINしない。複数DB書込みは操作IDを記録し、同じIDで冪等に再開する | legacyと新storeを物理統合しない。移行処理はstoreごとに再開可能な単位を定める |
| §7 migration | 適用済みmigrationを再生しない。Novel migration 005は既存`drafts`を削除して作り直す | 005を既存DBに再実行しない。checksumと適用記録を読み取り確認する |
| §8 backup | Registry、各Archive workspaceの`archive.sqlite3`/`raw/`、各Novel projectの`story.db`を一つのmanifestにまとめ、全writerを止めるか全対象の共通整合copy境界を使う | DB単体の別時点backupを整合backup setと扱わない。WAL等も境界に含める |
| §8 restore | manifest hash/size、SQLite integrity/FK、Registry link、curation snapshot、raw artifact、draft chainをstageで確認する | staleな既存stage reportを現在の内容の検証証拠に流用しない |
| §9 Phase 6 | 実データ変更前にbackup manifest/hashとstage restoreを用意し、005を再実行せず、操作IDで繰返し検証する | この成果物は6-B/6-Cで実装・rehearsalする対象の実測値と差分を示す |
| §10 rollback | ID、raw、snapshot、draft history、migration history等の説明不能な差や互換性違反があれば切替を戻す | 6-Cのstage判定・後続Phase8のrollback条件に反映する。今回切替は行わない |

## 3. 実運用rootと観測時点

### NovelProduction

- runbookと`Manage-NovelProduction.ps1`が最後に指定したdata-rootは`D:\<migration-root>\Stage-<stamp>\restore-<id>\data`形式のstage root。現在もそのstage dataはローカルに存在する。
- 同じrunbookは元ノートPC側の`NovelProduction\data`が主PCから見えず、remote readも未実施と記録している。今回も旧ノートPC側pathは存在せず、原本rootは確認できなかった。今回確認できたNovelデータはローカルstageの内容。
- runbookの記載と異なり、観測時点でNovelProduction想定port 18767/18768にlistenerはなかった。運用state fileのAPI PIDにも現行processが一致しなかった。見つかった`novel-api.exe`は`pytest`の一時data-rootを使うprocess群で、stage data-rootを使う現行API processは確認できなかった。
- よって上記stage rootは**最後に設定されたroot候補**であり、現在のserving rootとしては確認できていない。
- shell環境では`NOVEL_ARCHIVE_WORKSPACE_ROOTS`が未設定。API processも停止しているため、Novel APIの実効allow-listは今回確認できていない。

### AAArchive

- AAArchiveの運用scriptは`AAARCHIVE_WORKSPACE_ROOTS`をrepository配下の単一configured rootに設定する。MCPの現在の`project_list`は1つのruntime `root_id`配下に5 projectを返した。`root_id`は列挙順から作られるselectorであり、永続IDにしない。
- port 8766にはAAArchive側processが存在した。設定scriptとsource code上のdiscoveryはconfigured root本体および直下directoryまでで、さらに深いdirectoryは一覧対象外。
- configured root本体＋直下にA01–A05の5つの`archive.sqlite3`があり、MCP一覧の5 projectと対応した。さらに1階層深いA06にもDBがあったが、通常一覧には出ず、schema v6でrawもなかった。

### Registryとinternal storeの場所

- Registryの規定pathは`<data-root>/.registry/registry.sqlite3`。今回確認したstage rootとcheckoutの`data` rootには存在しなかった。既存Registry mappingは未観測。
- Phase 3 internal Archive storeの規定pathは`<data-rootの親>/.novelproduction-internal-archive/workspaces/<workspace_id>/`。stage親と現在checkout側の該当rootを確認したが、このworkspace store directoryは存在しなかった。
- したがって、以下の新store内容は現在DBからの実測ではなく、現在コードのschema/pathから記したもの。新storeへの既存row移行が済んでいるとは扱わない。

### 既存read-only gatewayで保持できる範囲

- APIの`ArchiveReadOnlySQLiteGateway`は、allowed root内の`archive.sqlite3`を`mode=ro`で開き、schema v7と`projects.id`のUUID存在だけを検証する。本文・raw・parse/match/classification/curation履歴を読む、別storeへ複製する、またはmigrationする機能はない。
- 現行Integrated Archive APIの読取先はPhase 3 internal storesで、legacy `archive.sqlite3`から履歴を投影するコードは確認できなかった。今回そのstore群は見つからなかった。
- したがって既存gateway単体で新storeへ移せる履歴はない。legacy DB/rawを変更せず保持すれば原記録は残るが、新store APIで利用するにはstore別の明示的なprojection/migrationが要る。targetに同等field/tableがない履歴はlegacy側に残す。

## 4. AAArchive legacy workspace inventory

### 4.1 workspace単位の概要

A01–A05はconfigured rootからdiscoverされるworkspace。A06はA05相当のさらに深いisolated copy。

| Alias | 配置区分 | `user_version` | user table数 | 全table行数 | DB bytes | project row | fetch/raw | raw bytes | raw照合 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| A01 | configured root本体 | 7 | 47 | 10,180 | 4,685,824 | 1 | 14 / 14 | 3,643,765 | 全14件存在、size/hash一致 |
| A02 | configured root直下 | 7 | 47 | 263,819 | 242,806,784 | 1 | 114 / 112 | 37,418,310 | 全112件一致。fetch 2件はfailedでrawなし |
| A03 | configured root直下 | 7 | 47 | 8,451,026 | 4,693,803,008 | 1 | 2,268 / 2,267 | 2,086,233,873 | 全2,267件一致 |
| A04 | configured root直下 | 7 | 47 | 372,296 | 272,330,752 | 1 | 249 / 249 | 58,784,128 | 全249件一致 |
| A05 | configured root直下 | 7 | 47 | 380,678 | 243,507,200 | 1 | 148 / 148 | 129,285,838 | 全148件一致 |
| A06 | A05のさらに深いisolated copy | 6 | 46 | 380,678 | 243,490,816 | 1 | 148 / 148 | 0 | raw実体なし、全148参照が欠損 |

A01–A05は同じschema v7/47-table構成で、5つのArchive project UUIDは相互に重複しない。A06はA05と同じproject UUID、全tableの観測row count、raw SHA集合を持つが、schema v6で`author_identity_cap_aliases`がなく、raw fileがない。configured rootの1階層下より深いためMCP discoveryにも現れない。A06を別projectとしてmerge/importせず、isolated copy/欠損rawとして区別して保持する。

A01–A05のrawは合計2,790 artifact、2,315,365,914 bytes。全参照についてdigest形式、root内path、存在、DB記録size、実SHA-256を検証し、欠損・size mismatch・hash mismatchは0件だった。A06を含めると、2 workspace pairでSHA集合の重複があり、pairwise overlap合計149件（うちA05/A06が148件）。hash一致だけでworkspaceを統合・deduplicateしない。

filesystem sidecar確認時点ではA01–A06すべてに`-wal`/`-shm`/`-journal` fileは見えなかった。これはwriter停止や共通checkpointを証明しない。AA DBの`integrity_check`/`foreign_key_check`件数は今回完了できていないため、schema上のPK/FK構造の採取と区別して6-Cのcopy/restore時に照合する。

### 4.2 schema tableごとのrow count

A01–A05は次の47 tableを持つ。A06はA05と同じrow countだが`author_identity_cap_aliases` table自体がない。

| Table | A01 | A02 | A03 | A04 | A05 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `aggregate_articles` | 3 | 100 | 2,091 | 214 | 120 |
| `aggregate_index_entries` | 64 | 0 | 0 | 0 | 120 |
| `article_observations` | 3 | 110 | 2,097 | 214 | 120 |
| `author_identities` | 0 | 1 | 1 | 2 | 1 |
| `author_identity_aliases` | 0 | 1 | 1 | 2 | 1 |
| `author_identity_cap_aliases` | 0 | 0 | 0 | 2 | 0 |
| `board_index_entries` | 661 | 13 | 0 | 0 | 291 |
| `boards` | 2 | 1 | 3 | 3 | 2 |
| `candidate_evidence` | 2 | 0 | 0 | 29 | 25 |
| `classification_listed_candidates` | 0 | 39,935 | 1,183,630 | 65,401 | 76,261 |
| `classification_listed_items` | 0 | 8,267 | 197,565 | 7,417 | 8,437 |
| `classification_post_observations` | 0 | 13,065 | 1,276,578 | 26,578 | 26,987 |
| `classification_run_articles` | 0 | 160 | 1,805 | 213 | 120 |
| `classification_runs` | 0 | 4 | 8 | 1 | 1 |
| `curation_author_overrides` | 0 | 704 | 0 | 121 | 2 |
| `curation_episode_articles` | 0 | 100 | 1,805 | 213 | 120 |
| `curation_episodes` | 0 | 115 | 1,805 | 267 | 120 |
| `curation_item_spans` | 0 | 6 | 0 | 8 | 150 |
| `curation_items` | 0 | 6,571 | 197,568 | 9,999 | 8,735 |
| `curation_relations` | 0 | 112 | 7 | 138 | 168 |
| `curation_revisions` | 0 | 266 | 115 | 411 | 160 |
| `curation_run_semantic_results` | 0 | 9,179 | 900 | 0 | 296 |
| `curation_runs` | 0 | 2 | 8 | 1 | 1 |
| `curation_seed_candidates` | 0 | 35,183 | 1,183,630 | 65,401 | 76,261 |
| `curation_seed_items` | 0 | 5,867 | 197,565 | 7,417 | 8,733 |
| `curation_seed_semantic_results` | 0 | 5,861 | 550 | 0 | 296 |
| `discovery_candidates` | 2 | 0 | 0 | 28 | 25 |
| `fetch_records` | 14 | 114 | 2,268 | 249 | 148 |
| `listed_posts` | 161 | 6,447 | 221,727 | 7,536 | 8,437 |
| `match_candidates` | 793 | 35,183 | 1,451,071 | 67,300 | 76,281 |
| `match_decisions` | 0 | 40 | 0 | 2 | 0 |
| `match_runs` | 1 | 100 | 2,580 | 218 | 121 |
| `parse_diagnostics` | 5 | 119 | 25 | 2 | 4 |
| `parse_records` | 17 | 141 | 2,274 | 244 | 150 |
| `post_classifications` | 0 | 13,065 | 1,276,578 | 26,578 | 26,987 |
| `post_observations` | 4,000 | 9,179 | 580,889 | 26,578 | 26,987 |
| `post_references` | 731 | 254 | 44,809 | 3,260 | 3,305 |
| `posts` | 3,000 | 9,179 | 580,589 | 26,578 | 26,987 |
| `projects` | 1 | 1 | 1 | 1 | 1 |
| `raw_artifacts` | 14 | 112 | 2,267 | 249 | 148 |
| `semantic_results` | 0 | 9,179 | 900 | 3,824 | 296 |
| `semantic_task_context` | 0 | 45,832 | 4,482 | 19,058 | 1,416 |
| `semantic_tasks` | 0 | 9,180 | 900 | 3,824 | 296 |
| `source_link_candidates` | 418 | 47 | 31,583 | 2,658 | 1,446 |
| `source_seeds` | 0 | 0 | 0 | 1 | 2 |
| `thread_observations` | 4 | 11 | 176 | 28 | 25 |
| `threads` | 284 | 13 | 175 | 28 | 88 |

### 4.3 主要PK/FK・revision観測

- `projects.id`は各workspace内のproject UUID primary key。`threads.id`, `posts.id`, `post_observations.id`, `fetch_records.id`, `parse_records.id`, `match_runs.id`, `curation_*`のinteger IDはDB内local keyであり、workspaceを越えたglobal identityではない。
- `threads.board_id → boards.id`; `posts.thread_id → threads.id`; `post_observations.post_id → posts.id`、`post_observations.parse_id → parse_records.id`; `fetch_records.project_id → projects.id`および`artifact_sha256 → raw_artifacts.sha256`; `parse_records.fetch_id → fetch_records.id`および`artifact_sha256 → raw_artifacts.sha256`。
- `aggregate_articles.id`はarticle PK。`article_observations.article_id → aggregate_articles.id`、`listed_posts.article_id → aggregate_articles.id`。parse observationとlistingもそれぞれparse IDを参照する。
- `match_candidates`は`match_runs`、listed post、post observationを参照し、`match_decisions`はcandidateを参照する。classification tablesはrun、post、observation、listing/candidateのFKで関連する。
- `curation_revisions.id`はrow PK、`(curation_run_id, revision)`がrevision lineage。`curation_episodes`, `curation_items`, `curation_relations`, `curation_item_spans`はcuration/run/item/episodeとFKで接続される。
- configured A01–A05ではcuration run 12、revision rows 952、episodes 2,307、items 222,873、relations 425。relationsはcorrection 225、supplement 191、duplicate 9。statusesはcorrection applied 215/pending 10、supplement applied 187/rejected 4、duplicate applied 8/rejected 1。`curation_author_overrides`は計827 rows。
- A02/A03/A04/A05のrevision row数は266/115/411/160。A02/A03は複数runを含み、table内max revisionはrow countと同じではない。最大revision番号だけで履歴を再構成しない。
- schemaに独立したexport tableはない。exportはlegacy source/curation dataから生成される。Novel export/source snapshotの永続参照は後述のstory migration 010の対象で、このstageにはない。

## 5. NovelProduction story DB inventory

### 5.1 現在読めるstage data

全11 DBで`PRAGMA user_version=0`。Novelは`schema_migrations(version, checksum)`で履歴を持つ。P01はhidden directory内の旧DB、P02–P11は有効なproject slug directory 10件。実slugは保存しない。

| Alias | DB table数 | schema_migrations | 005適用/checksum | draft rows | stage report上のdraft rows | 備考 |
| --- | ---: | --- | --- | ---: | ---: | --- |
| P01 | 22 | 001–004 | 未適用 | 0 | 0 | hidden directory、project.jsonなし |
| P02 | 64 | 001–009 | 適用/一致 | 4 | 4 |  |
| P03 | 64 | 001–009 | 適用/一致 | 0 | 0 |  |
| P04 | 64 | 001–009 | 適用/一致 | 47 | 47 |  |
| P05 | 64 | 001–009 | 適用/一致 | 147 | 147 |  |
| P06 | 64 | 001–009 | 適用/一致 | 27 | 27 |  |
| P07 | 64 | 001–009 | 適用/一致 | 34 | 34 |  |
| P08 | 64 | 001–009 | 適用/一致 | 83 | report対象外 | 現在のstage reportにない追加DB |
| P09 | 64 | 001–009 | 適用/一致 | 53 | 53 |  |
| P10 | 64 | 001–009 | 適用/一致 | 299 | 267 | report作成後に32 rows増加 |
| P11 | 64 | 001–009 | 適用/一致 | 120 | 120 |  |

10 project DBのmigration 005 checksumは現行`005_structured_drafts.sql`と一致した。005はdraft body schemaを置き換える際に既存`drafts`を全削除するSQLを含む。適用済み10 DBでは絶対に再実行しない。現在11 DBを合わせたdraft rowsは814。親参照欠損、episode内revision gap、parent revisionが直前revisionでない件はいずれも0。

現在のstageにはSQLite `integrity_check`不一致0、`foreign_key_check`違反0。これは今回各DBを`mode=ro`で個別に確認した結果で、異なるDBやrawが共通時点のsnapshotであることを意味しない。

### 5.2 既存StageRestoreレポートとの差

- `stage-validation.json`は作成時点で10 DB/10 project IDを対象にし、記録済み全checkはtrue。記録draft rows合計は699。
- 今回の実体は11 DB/10有効slug directory。P08 DB 83 rowsがreportに含まれず、report対象のP10は267から299 rowsに増え、現在合計は814。
- data directoryには11個のzero-byte `-wal`、11個の`-shm` (合計360,448 bytes)があり、`-journal`は0件。stage reportと同じfile/hash setではない。reportは過去のstage validation証跡としてのみ残し、今のstageを検証済みとする根拠には使わない。

### 5.3 story schema/lineage

- P02–P11の`drafts`は`id`, `work_id`, `episode_id`, `revision`, `parent_draft_id`, `document_json`, `source_agent`, `change_summary`, `created_at`。PKはDB内`id`; episode/revision unique、親draftは同じwork/episodeの前revisionへFK。
- `schema_migrations`はP02–P11すべて001–009。migration 010 `archive_source_snapshots`は全11 DBで未適用で、`archive_source_snapshots`/`archive_source_adoptions` rowは存在しない。
- stage directoryの有効project slugは10件。`works.slug`はDB内work slugで、project directory slugとは別概念。どちらからもArchiveとのlinkを推測しない。
- P01は001–004のみの22-table DBでdrafts 0。P02–P11と同じprojectとして扱う根拠はないため保持対象には含め、統合IDを割り当てない。

## 6. Registryと新しいPhase 3 store

| Owner/store | code上のpath/schema | 実データ観測 |
| --- | --- | --- |
| Integrated Registry | `<data-root>/.registry/registry.sqlite3`, user_version 1。`integrated_projects(integrated_project_id, created_at, updated_at)`、`archive_workspaces(workspace_id, root_path)`、`archive_project_links(integrated_project_id, workspace_id, archive_project_uuid)`、`novel_project_links(integrated_project_id, novel_slug)` | stage root/checkout data rootともDBなし。mappingなし |
| B1 source store | `<data-root parent>/.novelproduction-internal-archive/workspaces/<workspace_id>/source-store.sqlite3`, user_version 3。`workspace_metadata`, `sources`, `raw_artifacts`, `source_captures` | 規定pathにDBなし |
| C1 post parse | 同workspace directoryの`post-parse.sqlite3`, user_version 1。`parse_runs`, `parsed_posts`, `parsed_post_references`, `parse_diagnostics`, `parse_source_links` | DBなし |
| C2-A match/classification | `post-classification.sqlite3`, user_version 1。matching runs/items/candidatesとclassification runs/posts/observations/listings | DBなし |
| C2-B semantic tasks | `post-semantic-tasks.sqlite3`, user_version 1。`semantic_tasks`, `semantic_task_context`, `semantic_results` | DBなし |
| C3 curation/manual match | `post-curation.sqlite3`, user_version 1。`curation_runs`, candidates/listings, revisions/decisions, manual match revisions/decisions, snapshots/items | DBなし |
| 3-D episode restore | `post-episode-restores.sqlite3`, user_version 1。`episode_restore_revisions` | DBなし |
| Phase 4 source snapshot/adoption | 各`story.db`のmigration 010が`archive_source_snapshots`/`archive_source_adoptions`を追加 | 10 project DBで010未適用。snapshot/adoptionなし |

この構成では既存legacy `archive.sqlite3`とrawに加え、Registry、internal sibling workspaces配下の複数DB/raw、各`story.db`を別々にbackupする必要がある。ADRの「workspace単位archive.sqlite3/raw」を複数storeへ物理統合する判断は含まれない。6-Bで新storeが存在するdata-rootを再確認し、storeごとにmanifestへ列挙する。

## 7. table/field移行mappingと変換上の制約

| legacy/source fields | target/code fields | mapping rule / limitation |
| --- | --- | --- |
| `projects.id`, `name`, `created_at` | Registry `archive_project_links.archive_project_uuid`; `integrated_projects.integrated_project_id`; `archive_workspaces.workspace_id/root_path` | Archive UUIDは変更せず保管。workspace IDは各archive.sqlite3を持つworkspace rootごとにRegistryが別に保持する新identity。root path移動でも維持。`name/created_at`はRegistryに対応fieldがなくlegacyに残す。runtime `root-1`は保存しない。integrated UUIDをtitle/slug等から推測生成しない |
| `source_seeds.id`, `project_id`, `url`, `kind`, `created_at` | B1 `sources.archive_workspace_id`, `archive_project_uuid`, `archive_source_id`, `source_key`, `seed_kind`, `provenance_json` | 旧seed idは`(workspace_id, project_uuid, source_seed.id)`でlineage保持。configured 5 workspace全体でseed 3件。seedがないfetchからsource seedを捏造しない |
| `raw_artifacts.sha256`, `size_bytes`, `relative_path`, `created_at` | B1 `raw_artifacts.sha256`, `size_bytes`, `relative_path`, plus workspace `raw/` | raw bytesを変更せずcopy。digest/sizeを照合し、workspace-local pathを維持。configured raw 2,790件は一致。A06参照148件はraw欠損として記録し、A05 fileをA06へ暗黙に代入しない |
| `fetch_records.id`, `project_id`, `source_kind`, timestamps, `artifact_sha256`, URL/status/content/error fields | B1 `source_captures.capture_id`, `source_id`, `source_kind`, `started_at/finished_at`, `artifact_sha256`, request/final URL, HTTP status/content type | capture lineageはworkspace/project/legacy fetch idで別のmigration mapへ記録。HTTP captureは2xx限定で、local fileは`import_name`を持つ別branch。legacy failed fetch 2件(A02)と`error_kind/error_message`に同じtarget fieldがないため、legacyに残し成功captureへ変換しない |
| `parse_records.id`, `fetch_id`, `artifact_sha256`, adapter/revision, `input_fingerprint`, status/count | C1 `parse_runs.run_id`, `capture_id`, `raw_sha256`, `parser_id/version`, `settings_json`, `status`, `record_count` | legacy integer parse idをhash run_idと同一視しない。raw/capture/parser/settingsでrun identityが異なりうる。migration ledgerで旧parse id↔新run idを明示する。再parse禁止/不要 |
| `post_observations.id`, `post_id`, `parse_id`, ordinal/number/header/name/trip/email/date/uid/body/locator/deleted/body_state | C1 `parsed_posts(run_id, ordinal, original_number, number_raw, header_raw, name_raw, trip, email, datetime_raw/iso, uid, body, locator, deleted, body_missing, body_state)` | target keyは`(run_id, ordinal)`。legacy canonical `posts.id`とobservation IDはtargetに同じfieldがないためmapping ledgerで保持。`body_missing`を単純推測せず、明示状態値だけで対応する |
| `post_references.id`, `post_observation_id`, ordinal/kind/text/url/targets | C1 `parsed_post_references(run_id, post_ordinal, ordinal, kind, reference_text, url, target_*)` | run/ordinalをlineage経由で対応し、reference text/target valuesを再解析で作らない |
| `aggregate_articles`, `article_observations`, `listed_posts`, `source_link_candidates` | C1 `parse_runs(page_kind='aggregator_article')`, `parsed_posts`, `parsed_post_references`, `parse_source_links` | article integer IDsとrun/ordinal composite keyは異なる。source listing order, article identity, original thread referenceをlineageへ残す。code-only mappingでPK直結とみなさない |
| `match_runs`, `match_candidates`, `match_decisions` | C2-A `matching_runs`, `matching_run_*_inputs`, `matching_items`, `matching_candidates` | old integer run/candidate IDsとnew fingerprint/composite keysは別identity。manual decisions/status/evidenceを転記するとき再-matchしない。legacy PKは`(workspace, project, table, id)`で保存 |
| `classification_runs`, `post_classifications`, `classification_post_observations`, `classification_listed_items/candidates` | C2-A `classification_runs`, `classification_posts`, `classification_post_observations`, `classification_listings`, `classification_listing_candidates` | explicit enum/provenance/reason/evidenceを維持。new schemaにある`unknown`/`pending` defaultを使って旧null/unknownを確定値にしない。classified post keyはnew `(run_id, subject_key)` |
| `semantic_tasks`, `semantic_task_context`, `semantic_results` | C2-B同名semantic tables | task/result IDs、fingerprint、revision、context metadataをworkspace/project内でlineage保持。実データ新storeなし。内容再評価しない |
| `curation_runs`, `curation_revisions`, `curation_items`, `curation_item_spans`, `curation_relations`, `curation_author_overrides`, seed tables | C3 `curation_runs`, candidates/listings, `curation_revisions`, `curation_decisions`, manual-match revisions/decisions, snapshots/items | old revisionsは`operations_json/base_revision`; old item/relation/override rowsは状態・span/hash/evidenceを別fieldで持つ。new snapshot/decision shapeと1:1ではない。全revisionとpending/applied/rejected状態を保持し、latest-onlyでflattenしない、correction/supplement/duplicateを再推定しない |
| `curation_episodes`, `curation_episode_articles` | C3 immutable `curation_snapshots`/`curation_snapshot_items`; 3-D `episode_restore_revisions` | episode order/state and explicit selected source refsをrevisionに紐付ける。順序やroleを推測しない。legacy export rows自体はtableに存在しない |
| Novel `drafts.id/work_id/episode_id/revision/parent_draft_id/document_json/source_agent/change_summary/created_at` | 同一project `story.db` `drafts` | 全814 rowsを既存ID・revision・親関係ごと保持。既存DBへmigration 005を再実行しない。migration010 snapshot/adoptionは現在0/未適用で、元sourceとのリンクを生成しない |

**再開・冪等性単位:** copy setには一意な`backup_set_id`を付ける。将来のdata importは少なくとも`backup_set_id + source workspace identity + project UUID + source table + target store/schema + transform version`単位でoperation IDを持つ。row mappingはlegacy PK/hashを使い、target transaction内で冪等化し、完了済みtable/batchは再適用しない。複数storeにまたがる処理はADR §7の操作状態で未完了storeから再開する。Novel story DBはproject単位、Archiveはworkspace/project/store単位。migration 005は再開手段として使わない。

### 7.1 one-to-one targetがないlegacy table/field

下記は実schemaを読んだうえでのmapping候補と保持境界。targetにtableがない場合はlegacy DBの原記録を保持し、targetへ値を推測して埋めない。C1/C2-A/C2-B/C3はPhase 3 store alias。

| legacy table / field | target候補または保持先 | lossless mappingの限界・扱い |
| --- | --- | --- |
| `boards(id, provider, board_key, canonical_url)`、`threads(id, board_id, thread_key, title, canonical_url)`、`thread_observations(id, parse_id, thread_id, title, observed_url, thread_key_raw, metadata_json)` | C1 `parse_runs(source_url, title, page_metadata_json)`, `parse_source_links`, lineage map | 新storeにboard/thread canonical entity tableがない。run単位のpage metadataへ取り込める要素はあるが、old global identityと観測履歴はlegacy ID crosswalkなしに畳まない。 |
| `posts(id, thread_id, original_number)` と`post_observations`のobservation fields | C1 `parsed_posts(run_id, ordinal, original_number, number_raw, header_raw, name_raw, trip, email, datetime_raw/iso, uid, body, locator, deleted, body_missing, body_state)` | C1は(run_id, ordinal)の観測単位で、legacy canonical `posts.id`を受けるcolumnがない。legacy post/observation/parse IDを別lineage表に保持。 |
| `aggregate_articles(id, site_key, article_key, canonical_url)`、`aggregate_index_entries(id, parse_id, ordinal, article_url, title, display_text, episode_hint, published_at_raw, metadata_json)`、`article_observations`、`listed_posts` | C1 `parse_runs(page_kind='aggregator_article')`, `parsed_posts`, `parsed_post_references`, `parse_source_links` | article PK/index metadata/original-thread linkageに同一shapeのtableはない。本文/番号/URLなどfield別projectionは可能だが、article IDとmetadataはlineageまたはlegacyに保持。 |
| `source_link_candidates(id, parse_id, owner_kind, owner_ordinal, ordinal, url, purpose, display_text, target_board_key, target_thread_key, target_number)` | C1 `parse_source_links` | owner/run/ordinal/url/purpose/display/target numberは対応候補。target board/thread keysは同表にないためlineage metadataに保持するかlegacy側に残す。 |
| `author_identities(id, project_id, label, configured_by, evidence, config_fingerprint, created_at)`、`author_identity_aliases`、`author_identity_cap_aliases` | C2-A `author_identities(identity_id, project_uuid, config_fingerprint, config_json, created_at)` | alias rowsを`config_json`へ正確に包む場合もold IDと個別alias rowsをlineageに残す。A06にcap-alias tableはなく、A04に実row 2件。新しいauthor identityやaliasを推定しない。 |
| `discovery_candidates(id, url, provider, board_key, thread_key, status, timestamps)`、`candidate_evidence(id, candidate_id, source_parse_id, listed_post_id, post_observation_id, reference_url, reason, created_by, created_at)` | 対応するtarget tableなし。legacy `archive.sqlite3`を保持 | discovery candidateはC2 matching candidateとidentity/意味が同じとは限らない。evidence rowを別candidateに併合しない。 |
| `parse_diagnostics(id, parse_id, ordinal, code, severity, reference, message)` | C1 `parse_diagnostics(run_id, ordinal, code, severity, reference, message)` | old parse IDをC1 run IDへ明示crosswalkし、diagnostic ordinalとpayloadをそのまま移す。 |
| `classification_run_articles(id, classification_run_id, article_parse_id, match_run_id, match_run_fingerprint, active_decisions_fingerprint)` | C2-A `classification_runs`, `matching_run_article_inputs`, `classification_listings` | old run/articleごとのfingerprint bindingと新runのcomposite keysに直接対応するrowはない。全fingerprintとold IDsをlineageに保存し、適合を確認してからprojection。 |
| `curation_seed_items`, `curation_seed_candidates`, `curation_seed_semantic_results`, `curation_run_semantic_results` | C3 `curation_candidates`, `curation_match_candidates`のsemantic/task参照 | targetはsubject key/candidateベースでlegacy integer seed-item PKや複合link tableを持たない。legacy join pathとPKをlineageに残し、結べないsemantic rowを落とさずlegacyに保持。 |
| `curation_author_overrides(id, classification_post_id, original_post_id, post_observation_id, body_sha256, actor_status, evidence_observation_ids_json, reason, actor_label, revision, created_at)` | C3 `curation_decisions`/snapshot evidenceに部分対応候補。専用override tableなし | actor-status overrideとcuration accept/exclude decisionは同じ意味と確認できない。原row/IDを保持し、決定値へ翻訳しない。 |
| `curation_episodes`, `curation_episode_articles`, `curation_item_spans` | C3 `curation_snapshots`/`curation_snapshot_items`; 3-D `episode_restore_revisions.documents_json` | episodeの統合・順序根拠、spanに同じshapeのtarget tableはない。revision-bound document化する場合も元revision/row IDとのlineageが必要。 |
| `curation_revisions(id, curation_run_id, revision, base_revision, request_fingerprint, actor_label, operations_json, summary_json, created_at)` | C3 `curation_revisions` + `curation_decisions` | C3 revision rowはoperation count/fingerprintを持つがold `operations_json`/`base_revision`/summary shapeの同一fieldはない。全revisionとoperations payloadをlegacy保持し、C3 projectionだけで原historyを置換しない。 |
| `curation_items` (seed/classification/post/article/candidate refs, body hash, episode/order/role/acceptance/reason/revision) | C3 `curation_candidates`, `curation_decisions`, `curation_snapshot_items` | C3 snapshotはsubject単位のdecision一覧。span、episode、article order、item role/acceptance、source IDのすべては表現できないため、row-level crosswalkとlegacy側の残存データが必要。 |
| `curation_relations`のcorrection/supplement/duplicate status、replacement/span fields | 対応するtarget tableなし | C3の正規化tableにrelation edge、replacement text/spanがない。完全なlegacy rowを保持し、明示した変換規則ができてから利用する。 |
| `match_decisions(id, match_candidate_id, decision, actor, reason, revision, created_at)` | C3 `manual_match_decisions`が候補 | targetのdecision値は`adopt/reject/hold`で、keyにcuration/candidate lineageが要る。enumとcandidate identityが厳密に対応する場合だけ変換し、それ以外は全decision/IDをlegacyに保持する。 |
| Story `drafts`とmigration 010 snapshot/adoption参照 | 同一projectの`story.db`; 新`archive_source_snapshots`/`archive_source_adoptions` | draftsは元のDBで保持する。migration 010のrowは現状なく、title/contentの類似からsource referenceを作らない。 |

`match_runs`, `match_candidates`, `classification_runs`, `classification_listed_items/candidates`, `post_classifications`, `semantic_tasks/context/results`は§7に示すtarget familyを持つが、legacy integer ID、複数組合せ/改訂履歴、target composite/fingerprint identityは異なる。insert前に明示lineage rowとtable別件数/衝突集計が必要。現在target storeがないため、row mapping実行結果は未観測。

## 8. 未移行/未対応/未確認

| 項目 | 状態 | 理由/次に必要な情報 |
| --- | --- | --- |
| 旧ノートPCのoriginal Novel data-root | 未確認・アクセス不能 | 現在のhostに存在せず、remote取得はしていない。6-Cでsource host/bundleの所在を確定する |
| Novel API実効Archive allow-list | 未確認 | 調査時にAPI processなし、shell env unset。6-B/6-Cで使う実runtime environmentを確認する |
| Registry mapping | 未作成/未観測 | registry.sqlite3なし。5 legacy Archive UUIDと10現行Novel slug間に既存linkがあるとは言えない。題名・本文・類似slugから結びつけない |
| Phase 3 separate store rows | 未作成/未観測 | code pathにDBなし。legacy historyが新storeにimport済みとは扱わない |
| A06 raw | 148 missing files | nested v6 copyはraw directoryなし。copy元のA05に同一SHA referencesはあるがA06へ補填しない |
| current stage-validation | stale | 10 DB/699 drafts reportに対し実体11 DB/814 drafts。現stageの再manifestが必要 |
| legacy failure records in B1 capture schema | 一部未対応 | 2 failed fetchとerror fieldsがtarget capture schemaにない。legacy DBを保持し、失敗情報を成功captureとして変換しない |
| Legacy numeric IDs vs new composite/fingerprint IDs | 変換未決 | `parse_runs`, match/classification, curation snapshots等はidentity/key shapeが異なる。migration ledgerを設計し、旧IDをsource lineageとして保存する |
| Legacy export history | 独立rowなし | exportはsource/curation projection。Novel migration010 snapshot/adoption dataは未適用/未作成 |

## 9. 6-B/6-C向けbackup・stage・restore判断材料

### backup対象

- Registry path（現状なし）と、全Archive workspaceの全`archive.sqlite3`、同workspace `raw/`、configured root内の深いisolated copyも含む未登録file。
- 存在する場合の全Phase 3 independent DBとそれぞれのraw directory: `source-store.sqlite3`, `post-parse.sqlite3`, `post-classification.sqlite3`, `post-semantic-tasks.sqlite3`, `post-curation.sqlite3`, `post-episode-restores.sqlite3`。
- 全Novel projectの`story.db`、`project.json`、data-root配下の他のmanifest対象file/directory。今回のstageでは11 story.dbを観測。
- data-root/Archive allow-list/service routingに必要な非secret設定のversioned inventory。Tunnel profile/credentialなどsecretを含むfileがbackupに必要なら、manifestにはrole/relative reference/size/hashだけを持たせ、payloadは別の暗号化保管先に置く。本文/秘密値はGitHub/TaskHub commentへ置かない。

### manifestに必要な項目

`backup_set_id`; 作成UTC; copy boundary方式/開始終了時刻; source root roleと匿名stable alias; DB/store role; Registry workspace UUID/Archive project UUID/Novel slug（private payload側のみ、Git文書には書かない）; relative path; byte size; SHA-256; SQLite `user_version`とschema hash; migration ledger version/checksum; table別件数; PK/FK check結果; `-wal`/`-shm`/`-journal`の存在/bytes/扱い; raw DB referenceと実fileのhash/size一致; sourceからtargetへのlegacy-ID lineage map revision; manifest generator/version。

### 容量と配置候補

- 観測時点で走査したAAArchive physical root全体（A01–A06、nested A06を含む）は2,796 files、8,015,990,298 bytes（DB 5,700,624,384 bytes + configured A01–A05 raw 2,315,365,914 bytes）。A06 DBは含むがA06 raw実体はない。Novel stage data rootは40,142,253 bytes。
- D:の空きは観測時641,389,522,944 bytes。同じvolume上の既存migration/staging parent内に新しい一意なsiblingを作る候補なら、観測分のsource + backup + stage restore約24.2 GBを収容できる余裕がある。既存stage/data directoryを再利用・上書きしない。6-B時に新storeと設定の容量を足し直す。
- C:の空きは48,375,726,080 bytes。D:候補を使う判断は一時観測値に基づき、作業時に再確認する。

### 一貫copy境界

今回AAArchive側は稼働processが観測され、5 configured DB/rawを別々に読んだ。Novel APIは想定portでlistenerを確認できなかったが、stageにはWAL/SHM sidecarとstage report後の差分がある。したがって、今回の個別readや旧stage bundleを全store共通時点のbackupと扱わない。6-B/6-CではArchiveの書込み主体とNovel data-rootを再同定し、ADR §8どおりwriter quiescenceまたは全対象に及ぶ整合copy境界を選ぶ。個別SQLite Backup API結果だけを全workspace共通境界とは呼ばない。

### restore照合とrollback条件

新しいunique stageへrestoreし、manifest全file size/hash、SQLite integrity/FK、schema/migration history、project/workspace UUIDの対応、raw hash/size、全table rows/primary-key lineage、curation revision/correction/supplement references、Novel 005 ledger/checksum、draft revision/parent chain、source snapshot/adoption refs、公開API/export互換を照合する。差分はsource alias/table/identityまで説明できる状態で記録する。

manifest差、未説明row/ID欠損、raw欠損またはhash/size mismatch、DB/FK不整合、005履歴の不一致、Registry/Archive/Novel link誤対応、curation/snapshot/draft chain欠損、既存API/Export契約違反があればstageをpromoteしない。旧rootとbackupを保持してmapping/restoreを直す。後続cutover後に同条件が見つかった場合はADR §10の手順で元root/routingに戻す。data fileをmerge/削除して帳尻を合わせない。

## 10. 参照した実装・運用資料

- 承認済みADR: `docs/superpowers/specs/2026-12-26-novelproduction-aaarchive-integration-architecture-design.md` §7–10。
- Registry schema/identity: `CORE/src/novel_core/_integrated_project_registry_schema.py`, `CORE/src/novel_core/integrated_project_registry.py`, `docs/superpowers/specs/2026-12-26-novelproduction-integrated-registry-phase2a-spec.md`。
- Archive read-only identity gatewayとIntegrated Archive読取service: `API/src/novel_api/integrated_project_archive_gateway.py`, `API/src/novel_api/integrated_archive_service.py`（gatewayは`mode=ro`でschema v7とproject UUID/allowed rootを確認し、serviceはinternal storesを開く）。legacy row historyを別DBへ移すgateway機能はない。
- Archive store path/schema: `CORE/src/novel_core/internal_archive_source_store.py`, `_internal_archive_source_store_support.py`, `_internal_archive_post_parse_store_support.py`, `_internal_archive_classification_schema.py`, `_internal_archive_semantic_schema.py`, `_internal_archive_curation_schema.py`, `_internal_archive_episode_restore_schema.py`。
- Novel migration history: `CORE/src/novel_core/database.py`, `CORE/migrations/004_drafts.sql`, `005_structured_drafts.sql`, `010_archive_source_snapshots.sql`。
- 観測した運用設定: `docs/runbooks/main-pc-migration.md`, `scripts/ops/Manage-NovelProduction.ps1`。これらは既存untracked user assetsであり、変更対象ではない。
- AAArchive参照checkout: workspace root運用script/sourceとSQLiteのschema/row/raw metadataを読み取り参照した。AAArchive checkoutへは書き込んでいない。
